import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor

from unittest.mock import patch

from elanx import lakefile, main, metadata


ROOT = Path(__file__).resolve().parents[1]
LEAN = "v4.36.0"
TOOLCHAIN = f"leanprover/lean4:{LEAN}"

FAKE_ELAN = """
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with Path(os.environ["ELANX_TEST_LOG"]).open("a") as log:
    print(json.dumps({"args": args, "cwd": str(Path.cwd())}), file=log)
if "lake" in args and "update" in args:
    if os.environ.get("ELANX_TEST_FAIL_UPDATE"):
        sys.exit(29)
    Path("lake-manifest.json").write_text("{}", encoding="utf-8")
if args[-3:] == ["exe", "cache", "get"] and os.getenv("ELANX_TEST_FAIL_CACHE"):
    sys.exit(31)
if "--run" in args or "lake" not in args:
    sys.exit(int(os.environ.get("ELANX_TEST_EXIT_CODE", "0")))
"""


class CliTests(unittest.TestCase):
    def setUp(self):
        # isolate the cache and log fake elan calls
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.cache = self.temp / "cache"
        self.log = self.temp / "elan.jsonl"
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        elan = bin_dir / "elan"
        elan.write_text(f"#!{sys.executable}\n{FAKE_ELAN}", encoding="utf-8")
        elan.chmod(0o755)
        path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        self.env = dict(os.environ, PATH=path, ELANX_TEST_LOG=str(self.log), XDG_CACHE_HOME=str(self.cache), HOME=str(self.temp), ELANX_CACHE_DIR=str(self.temp / "ignored"))

    def script(self, *, dependencies=None, version=LEAN):
        # exercise paths with spaces
        path = self.temp / "Sample file.lean"
        deps = "" if dependencies is None else f"-- dependencies = {json.dumps(dependencies)}\n"
        path.write_text(f'-- /// script\n-- lean = "{version}"\n{deps}-- ///\ndef main : IO Unit := pure ()\n', encoding="utf-8")
        return path

    def cli(self, *args, **extra_env):
        return subprocess.run([sys.executable, "-m", "elanx", *map(str, args)], cwd=ROOT, env={**self.env, **extra_env}, text=True, capture_output=True, timeout=20)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def updates(self):
        return [call for call in self.calls() if call["args"][-2:] == ["lake", "update"]]

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pinned_dependencies(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        for dep in project["project"]["dependencies"] + project["build-system"]["requires"]:
            self.assertRegex(dep, r"^[\w.-]+==[0-9]+(?:\.[0-9]+)*$")
        self.assertNotIn("# /// script", (ROOT / "elanx.py").read_text())

    def test_optimized_python(self):
        self.assert_success(self.cli("check", self.script(), PYTHONOPTIMIZE="1"))
        self.assertEqual(len(self.calls()), 1)

    def test_invalid_metadata_fails_under_optimization(self):
        script = self.script()
        script.write_text("-- /// script\n-- lean = \n-- ///\n")
        result = self.cli("check", script, PYTHONOPTIMIZE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_check_and_run_forward_arguments_and_exit_status(self):
        script = self.script()
        check = self.cli("check", script, ELANX_TEST_EXIT_CODE="11")
        run = self.cli("run", script, "--", "two words", "--flag", ELANX_TEST_EXIT_CODE="17")

        self.assertEqual(check.returncode, 11, check.stdout + check.stderr)
        self.assertEqual(run.returncode, 17, run.stdout + run.stderr)
        check_call, run_call = self.calls()
        self.assertIn(TOOLCHAIN, check_call["args"])
        self.assertEqual(check_call["args"][-2:], ["lean", str(script)])
        self.assertIn(TOOLCHAIN, run_call["args"])
        self.assertEqual(run_call["args"][-5:], ["lean", "--run", str(script), "two words", "--flag"])

    def test_run_without_separator(self):
        script = self.script()
        self.assert_success(self.cli("run", script))
        self.assert_success(self.cli("run", script, "Ada"))
        plain, positional = self.calls()
        self.assertEqual(plain["args"][-3:], ["lean", "--run", str(script)])
        self.assertEqual(positional["args"][-4:], ["lean", "--run", str(script), "Ada"])

    def test_flags_require_separator(self):
        self.assertNotEqual(self.cli("run", self.script(), "--flag").returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_separator_before_path(self):
        script = self.script()
        self.assert_success(self.cli("run", "--", script, "Ada"))
        self.assertEqual(self.calls()[0]["args"][-3:], ["--run", str(script), "Ada"])

    def test_invalid_command_arguments(self):
        self.assertNotEqual(self.cli("check", self.script(), "extra").returncode, 0)
        self.assertNotEqual(self.cli("cache", "unknown").returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_malformed_headers_fail_before_invoking_elan(self):
        script = self.temp / "Broken.lean"
        for content in (
            "-- /// script\n-- lean = \n-- ///\n",
            f'-- /// script\n-- lean = "{LEAN}"\n',
            '-- /// script\n-- lean = "nightly"\n-- ///\n',
            f'-- /// script\n-- lean = "{LEAN}"\n-- dependencies = ["repo"]\n-- ///\n',
        ):
            with self.subTest(content=content):
                script.write_text(content, encoding="utf-8")
                result = self.cli("check", script)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls(), [])

    def test_uncaught_errors_show_tracebacks(self):
        missing = self.temp / "missing.lean"
        broken = self.temp / "broken.lean"
        broken.write_text("-- /// script\n-- lean = \n-- ///")
        for path, error in [(missing, "FileNotFoundError"), (broken, "TOMLDecodeError"), (self.script(version="nightly"), "AssertionError")]:
            with self.subTest(error=error):
                result = self.cli("check", path)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Traceback", result.stderr)
                self.assertIn(error, result.stderr)
        self.assertEqual(self.calls(), [])

    def test_invalid_dependency_specs(self):
        for deps in ["a/b@v1", [42], ["../b@v1"], ["a/b@-flag"], ["a/b@v1", "c/b@v2"], ["a/elanx_env@v1"]]:
            with self.subTest(deps=deps), self.assertRaises(AssertionError):
                metadata(self.script(dependencies=deps))

    def test_dependency_order_and_script_edits_reuse_cache(self):
        deps = ["a/b@v1", "c/d@v2"]
        self.assert_success(self.cli("check", self.script(dependencies=deps)))
        script = self.script(dependencies=deps[::-1])
        script.write_text(script.read_text() + "#check Nat\n")
        self.assert_success(self.cli("check", script))
        self.assertEqual(len(self.updates()), 1)

    def test_failed_mathlib_download_is_retried(self):
        script = self.script(dependencies=["leanprover-community/mathlib4@v4.36.0"])
        failed = self.cli("check", script, ELANX_TEST_FAIL_CACHE="1")
        self.assertEqual(failed.returncode, 31)
        self.assertNotIn("Traceback", failed.stderr)
        self.assertEqual(len(self.calls()), 2)
        self.assert_success(self.cli("check", script))
        self.assertEqual(len([c for c in self.calls() if c["args"][-3:] == ["exe", "cache", "get"]]), 2)

    def test_script_flags_are_opaque(self):
        script = self.script()
        args = ["--help", "--some_flag", "--", "", "two words"]
        self.assert_success(self.cli("run", script, "--", *args))
        self.assertEqual(self.calls()[0]["args"][-len(args):], args)

    def test_raw_github_script(self):
        url = "https://raw.githubusercontent.com/metareflection/elanx/main/examples/batteries.lean"
        source = (ROOT / "examples/batteries.lean").read_bytes()

        def invoke(argv, cwd):
            if argv[-1] == "update":
                return 0
            path = Path(argv[-2])
            self.assertEqual(path.read_bytes(), source)
            self.assertEqual(argv[-3:], ["--run", path, "Ada"])
            return 17

        with patch("urllib.request.urlopen", return_value=io.BytesIO(source)), patch("elanx.user_cache_path", return_value=self.cache), patch("subprocess.call", side_effect=invoke) as call:
            self.assertEqual(main("run", url, ("Ada",)), 17)
            path = call.call_args.args[0][-2]
            self.assertFalse(path.exists())

    def test_elan_home_fallback(self):
        home_bin = self.temp / ".elan/bin"
        home_bin.mkdir(parents=True)
        (home_bin / "elan").symlink_to(self.temp / "bin/elan")
        script = self.script(dependencies=["user/repo@v1"])
        self.assert_success(self.cli("run", script, "--", "Ada", PATH=str(self.temp)))
        self.assertEqual(len(self.updates()), 1)
        self.assertEqual(self.calls()[-1]["args"][-3:], ["--run", str(script), "Ada"])

    def test_path_precedes_home(self):
        home_bin = self.temp / ".elan/bin"
        home_bin.mkdir(parents=True)
        (home_bin / "elan").symlink_to("/bin/false")
        self.assert_success(self.cli("check", self.script()))

    def test_missing_elan(self):
        result = self.cli("check", self.script(), PATH=str(self.temp), ELAN_HOME=str(self.temp))
        self.assertEqual(result.returncode, 1)
        self.assertIn("elan", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_cache_commands_removed(self):
        for action in ["list", "clean"]:
            self.assertNotEqual(self.cli("cache", action).returncode, 0)
        self.assertFalse(self.cache.exists())

    def test_workspace_keeps_previous_cache_key(self):
        url = "https://github.com/user/repo.git"
        expected = f'name = "elanx_env"\n\n[[require]]\nname = "repo"\ngit = "{url}"\nrev = "v1"\n'
        self.assertEqual(lakefile({"repo": (url, "v1")}), expected)

    def test_concurrent_checks_share_one_update(self):
        script = self.script(dependencies=["user/repo@v1"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            checks = [pool.submit(self.cli, "check", script) for _ in range(2)]
            for check in checks:
                self.assert_success(check.result())
        self.assertEqual(len(self.updates()), 1)

    def test_dependency_workspace_is_reused(self):
        script = self.script(dependencies=["user/repo@v1"])
        self.assert_success(self.cli("check", script))
        self.assert_success(self.cli("check", script))

        update, = self.updates()
        workspace = Path(update["cwd"])
        self.assertTrue(workspace.is_relative_to(self.temp))
        self.assertFalse((self.temp / "ignored").exists())
        self.assertEqual((workspace / "lean-toolchain").read_text(encoding="utf-8").strip(), TOOLCHAIN)
        self.assertIn("https://github.com/user/repo", (workspace / "lakefile.toml").read_text(encoding="utf-8"))
        checks = [call for call in self.calls() if call["args"][-3:] == ["lake", "lean", str(script)]]
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(call["cwd"] == str(workspace) for call in checks))

    def test_dependency_run_forwards_arguments_and_exit_status(self):
        script = self.script(dependencies=["user/repo@v1"])
        result = self.cli("run", script, "--", "two words", "--flag", ELANX_TEST_EXIT_CODE="17")
        self.assertEqual(result.returncode, 17, result.stdout + result.stderr)
        update, run = self.calls()
        self.assertEqual(run["cwd"], update["cwd"])
        self.assertEqual(run["args"][-9:], [TOOLCHAIN, "lake", "lean", str(script), "--", "--run", str(script), "two words", "--flag"])

    def test_dependency_workspace_key_includes_toolchain_and_revision(self):
        for version, revision in ((LEAN, "v1"), (LEAN, "v2"), ("v4.35.0", "v2")):
            script = self.script(version=version, dependencies=[f"user/repo@{revision}"])
            self.assert_success(self.cli("check", script))
        self.assertEqual(len({call["cwd"] for call in self.updates()}), 3)

    def test_mathlib_alias_and_cache(self):
        script = self.script(dependencies=["leanprover-community/mathlib@v4.36.0"])
        self.assert_success(self.cli("check", script))
        self.assert_success(self.cli("check", script))
        workspace = Path(self.updates()[0]["cwd"])
        spec = (workspace / "lakefile.toml").read_text()
        self.assertIn('name = "mathlib"', spec)
        self.assertIn("leanprover-community/mathlib4.git", spec)
        gets = [c for c in self.calls() if c["args"][-3:] == ["exe", "cache", "get"]]
        self.assertEqual(len(gets), 1)

    def test_failed_update_is_retried(self):
        script = self.script(dependencies=["user/repo@v1"])
        failed = self.cli("check", script, ELANX_TEST_FAIL_UPDATE="1")
        self.assertEqual(failed.returncode, 29)
        self.assertEqual(len(self.calls()), 1)

        self.assert_success(self.cli("check", script))
        self.assert_success(self.cli("check", script))
        self.assertEqual(len(self.updates()), 2)


if __name__ == "__main__":
    unittest.main()
