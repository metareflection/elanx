# leanx

Check a standalone Lean file or run its `main` with a pinned Lean version and
optional GitHub dependencies. Keep Lake projects out of your script directory.

Install [uv](https://docs.astral.sh/uv/) and [elan](https://github.com/leanprover/elan).
Git is required for remote dependencies. uv can supply Python 3.11 or newer.
**Only check or run files and dependencies you trust.** Lean elaboration and
Lake configuration can execute code with your permissions.

Save this as `hello.lean`:

```lean
-- /// script
-- lean = "v4.36.0"
-- ///

def main (args : List String) : IO Unit := do
  IO.println s!"Hello, {args.headD "Lean"}!"
```

Run directly from GitHub:

```sh
uvx --from git+https://github.com/metareflection/leanx.git leanx check hello.lean
uvx --from git+https://github.com/metareflection/leanx.git leanx run hello.lean -- Ada
# Hello, Ada!
```

For a persistent command, use
`uv tool install git+https://github.com/metareflection/leanx.git`.
Then try `leanx cache list` or `leanx cache clean`. Cleaning removes all
leanx dependency environments in the selected cache and retains elan toolchains.

## Dependencies

Start the file with a TOML comment block. Use a Lean release in `v4.x.y`
format and an optional list of `owner/repo@revision` strings.

```lean
-- /// script
-- lean = "v4.36.0"
-- dependencies = ["leanprover-community/mathlib@v4.36.0"]
-- ///

import Mathlib.Tactic.Positivity

example (x : Int) : 0 ≤ x^2 := by positivity
```

GitHub repository names must match Lake package names, except that
`leanprover-community/mathlib` maps to the `mathlib4` repository.
Use compatible releases. Revisions may be simple tags, branch names without
slashes, or commit hashes. Prefer full commit hashes for repeatability.
See [Batteries](examples/batteries.lean) for a smaller example.

elan installs the requested toolchain on demand. With no dependencies,
leanx invokes Lean directly. Otherwise it generates a Lake workspace keyed
by toolchain and dependencies, runs `lake update`, fetches Mathlib's binary
cache when applicable, and uses `lake lean` to build imports and check or run
the original file. Mathlib can require several GB. Dependency-backed programs
run with the cached workspace as their working directory. Pass absolute paths
for data files. Standalone scripts should not rely on sibling Lean modules.

The default cache is `$XDG_CACHE_HOME/leanx` or `~/.cache/leanx`.
Override it with `LEANX_CACHE_DIR`. Runs sharing an environment are serialized.
Editing the script reuses its environment. Moving a branch or tag does not
refresh an existing workspace until you clean the cache.

## Development

```sh
uv run python -m unittest discover -s tests -v
uv build
uvx --from ./dist/leanx-0.1.0-py3-none-any.whl leanx run examples/hello.lean -- Ada
```

The CLI tests use a fake elan on POSIX. The wheel command exercises real Lean.
The short form `uvx leanx` requires a separate PyPI release.
