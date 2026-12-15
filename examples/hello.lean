-- /// script
-- lean = "v4.36.0"
-- ///

def main (args : List String) : IO Unit := do
  IO.println s!"Hello, {args.headD "Lean"}!"
