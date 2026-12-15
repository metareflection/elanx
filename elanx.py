import hashlib
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import tomli_w
import tyro
from filelock import FileLock
from platformdirs import user_cache_path


def metadata(path: Path) -> tuple[str, dict[str, tuple[str, str]]]:
    # leading toml block -> lean version and git revisions
    lines = path.read_text(encoding="utf-8-sig").lstrip().splitlines()
    assert lines and lines[0].rstrip() == "-- /// script", "expected a leading -- /// script block"
    end = next((i for i, line in enumerate(lines) if line.strip() == "-- ///"), None)
    assert end is not None, "missing closing -- ///"
    block = [line.lstrip() for line in lines[1:end]]
    assert all(line.startswith("--") for line in block), "expected comments in script metadata"
    data = tomllib.loads("\n".join(line[2:] for line in block))
    version = data.pop("lean", None)
    deps = data.pop("dependencies", [])
    assert not data, f"unknown metadata keys: {', '.join(data)}"
    assert isinstance(version, str) and re.fullmatch(r"v4\.[0-9]+\.[0-9]+", version), "expected lean version like v4.36.0"
    assert isinstance(deps, list), "dependencies must be an array"

    packages = {}
    part = r"([A-Za-z0-9][A-Za-z0-9_.-]*)"
    for dep in deps:
        match = isinstance(dep, str) and re.fullmatch(f"{part}/{part}@{part}", dep)
        assert match, f"expected owner/repo@revision, got {dep!r}"
        owner, name, rev = match.groups()
        repo = name
        if owner == "leanprover-community" and name in ("mathlib", "mathlib4"):
            name, repo = "mathlib", "mathlib4"
        assert name not in packages and name != "elanx_env", f"conflicting package name: {name}"
        packages[name] = (f"https://github.com/{owner}/{repo}.git", rev)
    return version, packages


def lakefile(packages: dict[str, tuple[str, str]]) -> str:
    # sort dependencies to stabilize the workspace hash
    deps = (tomli_w.dumps(dict(name=name, git=url, rev=rev)) for name, (url, rev) in sorted(packages.items()))
    return 'name = "elanx_env"\n' + "".join("\n[[require]]\n" + dep for dep in deps)


def main(command: Literal["check", "run"], target: str, args: tuple[str, ...] = (), /) -> int:
    # bypass lake when the script has no dependencies
    assert command == "run" or not args, f"unexpected arguments for {command}"
    if target.startswith("https://raw.githubusercontent.com/"):
        with TemporaryDirectory() as tmp, urllib.request.urlopen(target, timeout=30) as response:
            script = Path(tmp) / "Script.lean"
            script.write_bytes(response.read())
            return main(command, str(script), args)

    path = Path(target).resolve(strict=True)
    version, packages = metadata(path)
    toolchain = "leanprover/lean4:" + version
    prefix = [shutil.which("elan") or Path.home() / ".elan/bin/elan", "run", "--install", toolchain]
    run = ["--run", path, *args] if command == "run" else []
    if not packages:
        return subprocess.call([*prefix, "lean", *(run or [path])])

    spec = lakefile(packages)
    digest = hashlib.sha256(f"1\n{toolchain}\n{spec}".encode()).hexdigest()
    env = user_cache_path("elanx").resolve() / f"env-{digest}"
    lake = [*prefix, "lake"]
    with FileLock(str(env) + ".lock"):
        assert not env.is_symlink(), f"refusing symlinked environment: {env}"
        ready = env / ".ready"
        if not ready.exists():
            env.mkdir(exist_ok=True)
            (env / "lean-toolchain").write_text(toolchain + "\n")
            (env / "lakefile.toml").write_text(spec)
            status = subprocess.call([*lake, "update"], cwd=env)
            if not status and "mathlib" in packages:
                status = subprocess.call([*lake, "exe", "cache", "get"], cwd=env)
            if status:
                return status
            ready.touch()
        extra = ["--", *run] if run else []  # lake and lean --run each consume a path
        return subprocess.call([*lake, "lean", path, *extra], cwd=env)


cli = partial(tyro.cli, main, prog="elanx")

if __name__ == "__main__":
    sys.exit(cli())
