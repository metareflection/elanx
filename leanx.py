import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from filelock import FileLock


# ===----------------------------------------------------------------------=== #
# script metadata
# ===----------------------------------------------------------------------=== #


def metadata(path: Path) -> tuple[str, dict[str, tuple[str, str]]]:
    # Read the leading TOML block and resolve Git dependency names.
    lines = iter(path.read_text(encoding="utf-8-sig").lstrip().splitlines())
    if next(lines, "").rstrip() != "-- /// script":
        raise ValueError("expected a leading -- /// script block")
    block = []
    for line in lines:
        line = line.strip()
        if line == "-- ///":
            break
        if not line.startswith("--"):
            raise ValueError("expected a comment in script metadata")
        block.append(line[2:])
    else:
        raise ValueError("missing closing -- ///")
    data = tomllib.loads("\n".join(block))
    version = data.pop("lean", None)
    deps = data.pop("dependencies", [])
    if data:
        raise ValueError(f"unknown metadata keys: {', '.join(data)}")
    if not isinstance(version, str) or not re.fullmatch(r"v4\.[0-9]+\.[0-9]+", version):
        raise ValueError("expected lean version like v4.36.0")
    if not isinstance(deps, list):
        raise ValueError("dependencies must be an array")
    packages = {}
    part = r"([A-Za-z0-9][A-Za-z0-9_.-]*)"
    for dep in deps:
        match = re.fullmatch(f"{part}/{part}@{part}", dep) if isinstance(dep, str) else None
        if match is None:
            raise ValueError(f"expected owner/repo@revision, got {dep!r}")
        owner, repo, rev = match.groups()
        name = repo
        if owner == "leanprover-community" and repo in ("mathlib", "mathlib4"):
            name, repo = "mathlib", "mathlib4"
        if name in packages or name == "leanx_env":
            raise ValueError(f"conflicting package name: {name}")
        packages[name] = (f"https://github.com/{owner}/{repo}.git", rev)
    return version, packages


def lakefile(packages: dict[str, tuple[str, str]]) -> str:
    # Keep package order stable across scripts sharing the same cache.
    text = 'name = "leanx_env"\n'
    for name, (url, rev) in sorted(packages.items()):
        text += f'\n[[require]]\nname = "{name}"\ngit = "{url}"\nrev = "{rev}"\n'
    return text


# ===----------------------------------------------------------------------=== #
# dependency environments
# ===----------------------------------------------------------------------=== #


def cache_root() -> Path:
    base = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    return Path(os.getenv("LEANX_CACHE_DIR") or base / "leanx").expanduser().resolve()


def manage(action: str) -> None:
    # Only list or remove workspaces marked as belonging to leanx.
    root = cache_root()
    if not root.is_dir():
        return
    for env in sorted(root.iterdir()):
        if not re.fullmatch("env-[a-f0-9]{64}", env.name):
            continue
        with FileLock(str(env) + ".lock"):
            if env.is_symlink() or not (env / ".leanx").is_file():
                continue
            if action == "clean":
                shutil.rmtree(env)
            else:
                print(env, (env / "lean-toolchain").read_text().strip())


def execute(path: Path, args: list[str] | None) -> int:
    # Invoke Lean directly unless imports require a Lake workspace.
    version, packages = metadata(path)
    home = Path(os.getenv("ELAN_HOME") or Path.home() / ".elan")
    elan = shutil.which("elan") or shutil.which("elan", path=str(home / "bin"))
    if not elan:
        raise ValueError("install elan first: https://github.com/leanprover/elan")
    toolchain = "leanprover/lean4:" + version
    prefix = [elan, "run", "--install", toolchain]
    run = [] if args is None else ["--run", path, *args]
    if not packages:
        return subprocess.call([*prefix, "lean", *(run or [path])])

    spec = lakefile(packages)
    digest = hashlib.sha256(f"1\n{toolchain}\n{spec}".encode()).hexdigest()
    env = cache_root() / f"env-{digest}"
    env.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(env) + ".lock"):
        env.mkdir(exist_ok=True)
        if env.is_symlink():
            raise ValueError(f"refusing symlinked environment: {env}")
        lake = [*prefix, "lake"]
        ready = env / ".ready"
        if not ready.exists():
            (env / "lean-toolchain").write_text(toolchain + "\n")
            (env / "lakefile.toml").write_text(spec)
            (env / ".leanx").touch()
            subprocess.run([*lake, "update"], cwd=env, check=True)
            if "mathlib" in packages:
                subprocess.run([*lake, "exe", "cache", "get"], cwd=env, check=True)
            ready.touch()
        # Lake builds imported modules. Lean consumes the path following --run.
        extra = ["--", *run] if run else []
        return subprocess.call([*lake, "lean", path, *extra], cwd=env)


# ===----------------------------------------------------------------------=== #
# command line
# ===----------------------------------------------------------------------=== #


def main() -> int:
    # Dispatch commands and propagate exit codes from Lean and Lake.
    parser = argparse.ArgumentParser(description="Run trusted Lean files with a pinned toolchain and optional Git dependencies.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="check a Lean file").add_argument("file", type=Path)
    run = sub.add_parser("run", help="execute main")
    run.add_argument("file", type=Path)
    run.add_argument("args", nargs=argparse.REMAINDER)
    sub.add_parser("cache", help="manage environments").add_argument("action", choices=["list", "clean"])
    opts = parser.parse_args()
    try:
        if opts.command == "cache":
            manage(opts.action)
            return 0
        return execute(opts.file.resolve(strict=True), getattr(opts, "args", None))
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError) as error:
        print(f"leanx: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
