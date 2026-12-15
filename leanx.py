# /// script
# requires-python = ">=3.11"
# dependencies = ["filelock>=3.16", "platformdirs>=4", "tomli-w>=1", "tyro>=1.0"]
# ///

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Literal

import tomli_w
import tyro
from filelock import FileLock
from platformdirs import user_cache_path


# ===----------------------------------------------------------------------=== #
# script metadata
# ===----------------------------------------------------------------------=== #


def require(condition: object, message: str) -> None:
    # keep input checks active under python -O
    if not condition:
        raise ValueError(message)


def metadata(path: Path) -> tuple[str, dict[str, tuple[str, str]]]:
    # leading lean comments -> toolchain + git revisions
    lines = path.read_text(encoding="utf-8-sig").lstrip().splitlines()
    require(lines and lines[0].rstrip() == "-- /// script", "expected a leading -- /// script block")
    end = next((i for i, line in enumerate(lines) if line.strip() == "-- ///"), None)
    require(end, "missing closing -- ///")
    block = [line.lstrip() for line in lines[1:end]]
    require(all(line.startswith("--") for line in block), "expected comments in script metadata")
    data = tomllib.loads("\n".join(line[2:] for line in block))
    version = data.pop("lean", None)
    deps = data.pop("dependencies", [])
    require(not data, f"unknown metadata keys: {', '.join(data)}")
    require(isinstance(version, str) and re.fullmatch(r"v4\.[0-9]+\.[0-9]+", version), "expected lean version like v4.36.0")
    require(isinstance(deps, list), "dependencies must be an array")

    packages = {}
    part = r"([A-Za-z0-9][A-Za-z0-9_.-]*)"
    for dep in deps:
        match = isinstance(dep, str) and re.fullmatch(f"{part}/{part}@{part}", dep)
        require(match, f"expected owner/repo@revision, got {dep!r}")
        owner, name, rev = match.groups()
        repo = name
        if owner == "leanprover-community" and name in ("mathlib", "mathlib4"):
            name, repo = "mathlib", "mathlib4"
        require(name not in packages and name != "leanx_env", f"conflicting package name: {name}")
        packages[name] = (f"https://github.com/{owner}/{repo}.git", rev)
    return version, packages


def lakefile(packages: dict[str, tuple[str, str]]) -> str:
    # canonical dependency order for the cache key
    deps = (tomli_w.dumps(dict(name=name, git=url, rev=rev)) for name, (url, rev) in sorted(packages.items()))
    return 'name = "leanx_env"\n' + "".join("\n[[require]]\n" + dep for dep in deps)


# ===----------------------------------------------------------------------=== #
# lake workspaces
# ===----------------------------------------------------------------------=== #


def cache_root() -> Path:
    # platform cache with an explicit workspace override
    return Path(os.getenv("LEANX_CACHE_DIR") or user_cache_path("leanx")).expanduser().resolve()


def manage(env: Path, action: str) -> None:
    # lock before checking ownership to avoid racing lake
    if not re.fullmatch("env-[a-f0-9]{64}", env.name):
        return
    with FileLock(str(env) + ".lock"):
        if env.is_symlink() or not (env / ".leanx").is_file():
            return
        if action == "clean":
            return shutil.rmtree(env)
        print(env, (env / "lean-toolchain").read_text().strip())


def prepare(env: Path, lake: list[str], toolchain: str, spec: str, mathlib: bool) -> None:
    # publish .ready only after all downloads succeed
    require(not env.is_symlink(), f"refusing symlinked environment: {env}")
    ready = env / ".ready"
    if ready.exists():
        return
    env.mkdir(exist_ok=True)
    (env / "lean-toolchain").write_text(toolchain + "\n")
    (env / "lakefile.toml").write_text(spec)
    (env / ".leanx").touch()
    subprocess.run([*lake, "update"], cwd=env, check=True)
    if mathlib:
        subprocess.run([*lake, "exe", "cache", "get"], cwd=env, check=True)
    ready.touch()


def execute(path: Path, args: tuple[str, ...] | None) -> int:
    # bypass lake for standalone scripts
    version, packages = metadata(path)
    home = Path(os.getenv("ELAN_HOME") or Path.home() / ".elan")
    elan = shutil.which("elan") or shutil.which("elan", path=str(home / "bin"))
    require(elan, "install elan first: https://github.com/leanprover/elan")
    toolchain = "leanprover/lean4:" + version
    prefix = [elan, "run", "--install", toolchain]
    run = [] if args is None else ["--run", path, *args]
    if not packages:
        return subprocess.call([*prefix, "lean", *(run or [path])])

    spec = lakefile(packages)
    digest = hashlib.sha256(f"1\n{toolchain}\n{spec}".encode()).hexdigest()
    env = cache_root() / f"env-{digest}"
    lake = [*prefix, "lake"]
    with FileLock(str(env) + ".lock"):
        prepare(env, lake, toolchain, spec, "mathlib" in packages)
        # lake and lean --run each consume a path
        extra = ["--", *run] if run else []
        return subprocess.call([*lake, "lean", path, *extra], cwd=env)


# ===----------------------------------------------------------------------=== #
# command line
# ===----------------------------------------------------------------------=== #


def main(command: Literal["check", "run", "cache"], target: str, args: tuple[str, ...] = (), /) -> int:
    # forward script argv unchanged after the path
    require(command == "run" or not args, f"unexpected arguments for {command}")
    if command != "cache":
        return execute(Path(target).resolve(strict=True), args if command == "run" else None)

    require(target in ("list", "clean"), "expected cache list or cache clean")
    root = cache_root()
    if not root.is_dir():
        return 0
    for env in sorted(root.iterdir()):
        manage(env, target)
    return 0


def cli() -> int:
    # keep script flags out of tyro option parsing
    argv = sys.argv[1:]
    if len(argv) > 2 and argv[0] == "run" and "--" not in argv[1:3]:
        argv.insert(2, "--")
    try:
        return tyro.cli(main, args=argv, prog="leanx")
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError) as error:
        print(f"leanx: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
