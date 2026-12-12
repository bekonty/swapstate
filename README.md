# swapstate

[![CI](https://github.com/bekonty/swapstate/actions/workflows/ci.yml/badge.svg)](https://github.com/bekonty/swapstate/actions/workflows/ci.yml)
[![Demo](https://img.shields.io/badge/demo-try%20it-c3202f)](https://bekonty.github.io/swapstate/)
[![License: MIT](https://img.shields.io/badge/license-MIT-182326)](LICENSE)

**A traceback shows where a program failed. swapstate shows which value caused it, and proves it by experiment.**

Give it one run that works and one that fails. It re-runs the failing one, replacing one variable
at a time with the value from the working run. When a swap makes the failure disappear, that
value is the cause. Repeat along the run and you get the path of the bug. No AI, no guessing.

![demo](docs/demo.gif)

**Try it in your browser: https://bekonty.github.io/swapstate/** (edit the code, nothing is uploaded)

## Use it with pytest

```bash
pip install git+https://github.com/bekonty/swapstate     # Python 3.13+, no dependencies
pytest --swapstate
```

Each failed test is compared with the passing test in the same file that runs most like it. Real
output for [`examples/`](examples):

```
compared with examples/test_shop.py::test_invoice_is_never_negative[rows0-True]
swapstate: AssertionError: assert -243.0 >= 0

  invoice.rows = [(12, 1.5), (1, 9)]   (with [(2, 1.5), (1, 9)] the failure is gone)
        |
    shop.py:2                count = sum(qty for qty, _ in rows)
        |
  invoice.count = 13   (with 3 the failure is gone)
        |
    shop.py:5                if count > 10:
    shop.py:6                rate = rate + 10
        |
  invoice.rate = 10   (with 0.1 the failure is gone)
        |
    shop.py:7                discount = total * rate
        |
  invoice.discount = 270.0   (with 1.2000000000000002 the failure is gone)
        |
    shop.py:8                return total - discount
        |
  AssertionError: assert -243.0 >= 0
```

`coupon` also differed between the two tests. Swapping it changed nothing, so it is not in the
chain. The bug is on line 6: the rate should grow by 0.10, not 10.

Choose the passing test yourself with `--swapstate-good NODEID`.

## Use it from Python

```python
from swapstate import explain

report = explain(lambda: invoice(small, True), lambda: invoice(large, False))
print(report)
report.lines      # [(file, line), ...] where the failure moved from one value to the next
```

## How well does it work?

It finds the bug's line often, but the chain can be long. Measured on 84 random one-line bugs in five
standard library parsers ([`bench/mutants.py`](bench/mutants.py)):

| | chain contains the buggy line | share of executed lines shown |
|---|---:|---:|
| **swapstate** | **70 of 84 (83%)** | 64% |
| lines that only the failing run executed | 57 of 84 (68%) | 26% |

The second row is a simple baseline, and per line shown it does better. What swapstate adds is the
explanation: which value carried the failure, and a tested swap for every step.

Results depend on the kind of code:

| module | found | share shown |
|---|---:|---:|
| textwrap | 8 of 9 | 37% |
| json.decoder | 17 of 20 | 52% |
| urllib.parse | 14 of 20 | 57% |
| configparser | 14 of 15 | 64% |
| shlex | 17 of 20 | 95% |

`shlex` reads one character at a time, the failure passes through every state of its loop, and the
chain is close to useless there. A typical bug took 147 runs.

On [QuixBugs](https://github.com/jkoppel/QuixBugs) ([`bench/run.py`](bench/run.py)) it found 17 of the
17 bugs it could be tried on, but showed 84% of the lines. Those programs are about 7 lines long, so this
says little. For 14 more programs no comparable passing input was found.

The table uses a seed that was not used while fixing the tool. Every case, misses included, is in
[`bench/mutants.json`](bench/mutants.json).

## How it works

1. **Align.** Both runs are traced. A point in one run matches a point in the other when the call
   stack is the same and has been seen the same number of times.
2. **Swap.** At a point, every variable that differs is a suspect, including object attributes and
   variables in calling functions. swapstate writes the good value into the live frame and lets
   the program continue. If no single swap helps, delta debugging finds a small set that does.
3. **Search.** Binary search finds the last point where the current cause still works. The lines
   right after it handed the failure to another variable.

Writing to a running frame became reliable in pure Python with
[PEP 667](https://peps.python.org/pep-0667/), so Python 3.13 is the minimum.
More in [docs/DESIGN.md](docs/DESIGN.md).

## When it does not work

- **Different expected results.** If the two tests expect different answers, good state cannot
  satisfy the failing test. swapstate says "no verdict". It fits crashes, endless loops,
  invariants (`>= 0`) and inputs that should give the same answer.
- **Side effects.** The code is run many times. Do not point it at code that writes to a real
  database or sends messages.
- **Unstable failures.** If the failing run does not repeat exactly, it stops.
- **Bugs that stay inside one variable.** `balance -= fee` with a wrong fee keeps the failure in
  `balance`, so that line may be missing from the chain.
- **Hidden state.** Loop iterators, half-evaluated expressions and C objects cannot be swapped.

**Known issue.** On CPython 3.13.1 the interpreter itself sometimes stopped responding while tracing code
that loops forever. It is rare in the current version (once in about 30 full benchmark runs), and the
cause is not known. Stop the process and run it again.

## Credits

The method is *cause transitions*, by Holger Cleve and Andreas Zeller:
[Locating Causes of Program Failures](https://kelloggm.github.io/martinjkellogg.com/teaching/cs490-sp23/assets/delta2.pdf)
(ICSE 2005), built on Zeller's *delta debugging*. This project is an independent implementation
for modern Python. [QuixBugs](https://github.com/jkoppel/QuixBugs) provides one of the benchmarks.

## Development

```bash
pip install -e ".[test]"
pytest
python -m http.server     # the demo, at http://localhost:8000
```
