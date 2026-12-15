import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LEAN = "v4.36.0"
TOOLCHAIN = f"leanprover/lean4:{LEAN}"

FAKE_ELAN = """
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with Path(os.environ["LEANX_TEST_LOG"]).open("a") as log:
    print(json.dumps({"args": args, "cwd": str(Path.cwd())}), file=log)
if "lake" in args and "update" in args:
    if os.environ.get("LEANX_TEST_FAIL_UPDATE"):
        sys.exit(29)
    Path("lake-manifest.json").write_text("{}", encoding="utf-8")
if "--run" in args or "lake" not in args:
    sys.exit(int(os.environ.get("LEANX_TEST_EXIT_CODE", "0")))
"""


class CliTests(unittest.TestCase):
    def setUp(self):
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
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "LEANX_TEST_LOG": str(self.log),
            "LEANX_CACHE_DIR": str(self.cache),
        }

    def script(self, *, dependencies=None):
        path = self.temp / "Sample file.lean"
        lines = ["-- /// script", f'-- lean = "{LEAN}"']
        if dependencies is not None:
            lines.append(f"-- dependencies = {json.dumps(dependencies)}")
        lines.extend(["-- ///", "def main : IO Unit := pure ()"])
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def cli(self, *args, **extra_env):
        return subprocess.run(
            [sys.executable, "-m", "leanx", *map(str, args)],
            cwd=ROOT,
            env={**self.env, **extra_env},
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
        ]

    def updates(self):
        return [
            call
            for call in self.calls()
            if "lake" in call["args"] and "update" in call["args"]
        ]

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_check_and_run_forward_arguments_and_exit_status(self):
        script = self.script()
        check = self.cli("check", script, LEANX_TEST_EXIT_CODE="11")
        run = self.cli(
            "run", script, "--", "two words", "--flag", LEANX_TEST_EXIT_CODE="17"
        )

        self.assertEqual(check.returncode, 11, check.stdout + check.stderr)
        self.assertEqual(run.returncode, 17, run.stdout + run.stderr)
        check_call, run_call = self.calls()
        self.assertIn(TOOLCHAIN, check_call["args"])
        self.assertEqual(check_call["args"][-2:], ["lean", str(script)])
        self.assertIn(TOOLCHAIN, run_call["args"])
        self.assertEqual(
            run_call["args"][-5:],
            ["lean", "--run", str(script), "two words", "--flag"],
        )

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

    def test_dependency_workspace_is_reused(self):
        script = self.script(dependencies=["user/repo@v1"])
        self.assert_success(self.cli("check", script))
        self.assert_success(self.cli("check", script))

        update, = self.updates()
        workspace = Path(update["cwd"])
        self.assertTrue(workspace.is_relative_to(self.cache))
        self.assertEqual(
            (workspace / "lean-toolchain").read_text(encoding="utf-8").strip(),
            TOOLCHAIN,
        )
        self.assertIn(
            "https://github.com/user/repo",
            (workspace / "lakefile.toml").read_text(encoding="utf-8"),
        )
        checks = [call for call in self.calls() if call["args"][-3:] == [
            "lake", "lean", str(script)
        ]]
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(call["cwd"] == str(workspace) for call in checks))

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
        failed = self.cli("check", script, LEANX_TEST_FAIL_UPDATE="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(len(self.calls()), 1)

        self.assert_success(self.cli("check", script))
        self.assert_success(self.cli("check", script))
        self.assertEqual(len(self.updates()), 2)

    def test_cache_list_and_clean(self):
        script = self.script(dependencies=["user/repo@v1"])
        self.assert_success(self.cli("check", script))
        update, = self.updates()
        workspace = Path(update["cwd"])
        listing = self.cli("cache", "list")

        self.assert_success(listing)
        self.assertIn(workspace.name, listing.stdout)
        self.assert_success(self.cli("cache", "clean"))
        self.assertFalse(workspace.exists())
        listing = self.cli("cache", "list")
        self.assert_success(listing)
        self.assertNotIn(workspace.name, listing.stdout)


if __name__ == "__main__":
    unittest.main()
