-- /// script
-- lean = "v4.36.0"
-- dependencies = ["leanprover-community/batteries@v4.36.0"]
-- ///

import Batteries.Data.List.Basic

def main (args : List String) : IO Unit := do
  IO.println s!"Hello, {args.headD "Lean"}!"
