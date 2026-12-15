-- /// script
-- lean = "v4.36.0"
-- dependencies = ["leanprover-community/mathlib@v4.36.0"]
-- ///

import Mathlib.Tactic.Positivity

example (x : Int) : 0 ≤ x^2 := by positivity
