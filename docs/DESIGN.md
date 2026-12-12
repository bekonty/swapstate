# swapstate: design

## Intent
A debugger shows where a program failed. swapstate shows which value caused the failure, and
proves it: put the value from a passing run into the failing run, and the failure goes away.

## Goals
- Explain one failure as a short chain of causes, each backed by a re-run.
- Work on plain Python functions and on pytest tests, with no dependencies.
- Say "no verdict" when the method does not apply.
- Publish accuracy on bugs somebody else wrote, misses included.

## Non-goals
Fixing code, guessing with a language model, programs whose re-runs touch the outside world.

## How it works
1. Run both cases and record every line event in the code under test. A *point* is the call stack
   (function and line of each frame) plus how many times that stack has been seen. Points present
   in both runs are comparable.
2. At a point, the candidates are variables that exist in both runs with different values, over
   the whole stack. Attributes of objects count as variables. Names bound to one mutable object
   are swapped together, so aliasing survives.
3. A swap re-runs the failing case and writes the passing run's value into the live frame.
   Result: `pass`, `fail` (same exception, same place) or `other`.
4. The cause at a point is one variable whose swap gives `pass`. If no single one does, ddmin
   shrinks the full set.
5. Binary search finds the last point where the current cause still works. The lines run between
   that point and the next are a *handover*: the failure moved to another variable there.

## Approaches considered
- **Cause transitions by experiment (chosen).** Every claim is tested. Costs re-runs.
- **Dynamic slicing.** One run, but reports everything that influenced the failure, not what
  matters to it.
- **Ask a language model.** Broad, but cannot prove its answer.

## Known limits
- Needs deterministic code without external side effects.
- Both cases must share an oracle. If the two tests expect different results, the passing state
  cannot satisfy the failing test, and swapstate reports no verdict.
- Binary search assumes a cause that stopped working does not start again.
- Values in the middle of an expression and C-level state are invisible.
