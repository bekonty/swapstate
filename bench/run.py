"""Measure swapstate on QuixBugs: small classic programs, each with one real bug.

    git clone https://github.com/jkoppel/QuixBugs bench/QuixBugs
    git -C bench/QuixBugs checkout 4257f44b0ff1181dedaedee6a447e133219fcebf
    python bench/run.py

For every program the failing input is the first usable one in QuixBugs' own tests. The passing
input is found by random edits of the failing one. Both cases must share one expectation:

- if the failing input crashes or never ends, the expectation is "ends without an error";
- if it gives a wrong answer, both inputs must have the same correct answer.

Programs without such an input are counted as not applicable.
"""

import copy
import difflib
import importlib
import json
import random
import sys
import types
from pathlib import Path

from swapstate import NoVerdict, explain
from swapstate.core import _Tracer

HERE = Path(__file__).parent
QUIX = HERE / "QuixBugs"
STEPS = 5_000


def load(package, name):
    sys.path.insert(0, str(QUIX / package))
    sys.modules.pop(name, None)
    try:
        module = importlib.import_module(name)
    finally:
        sys.path.pop(0)
        sys.modules.pop(name, None)
    return getattr(module, name)


def call(func, args):
    result = func(*copy.deepcopy(args))
    return list(result) if isinstance(result, types.GeneratorType) else result


def normal(value):
    return json.loads(json.dumps(value))


def in_quixbugs(code):
    return "python_programs" in code.co_filename


def outcome(func, args):
    """(answer, ok) under a step limit, so that endless loops end."""
    box = []
    error, _ = _Tracer(in_quixbugs, STEPS).run(lambda: box.append(normal(call(func, args))))
    return (box[0], True) if error is None and box else (None, False)


def edit(value, rng):
    """One small random change somewhere in the arguments."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return rng.choice([value - 1, value + 1, value // 2, rng.randint(0, 20)])
    if isinstance(value, float):
        return rng.choice([value / 2, value * 2, value + 1])
    if isinstance(value, str):
        chars = edit(list(value), rng) if value else [rng.choice("ab()1 ")]
        return "".join(map(str, chars))
    if isinstance(value, list) and value:
        new, i = list(value), rng.randrange(len(value))
        action = rng.choice(["drop", "swap", "copy", "edit", "edit"])
        if action == "drop":
            del new[i]
        elif action == "copy":
            new.insert(i, copy.deepcopy(new[i]))
        elif action == "swap":
            j = rng.randrange(len(new))
            new[i], new[j] = new[j], new[i]
        elif isinstance(new[i], str) and len(new[i]) == 1:
            new[i] = rng.choice(value)
        else:
            new[i] = edit(new[i], rng)
        return new
    return value


def find_pair(buggy, correct, tests, rng, tries=1000):
    failing = []
    for args in tests:
        want, valid = outcome(correct, args)
        got, finished = outcome(buggy, args)
        if valid and (got, finished) != (want, True):
            failing.append((args, want, finished))
    for args, want, finished in failing[:3]:
        for _ in range(tries):
            other = args
            for _ in range(rng.randint(1, 4)):
                i = rng.randrange(len(args))
                other = [edit(a, rng) if i == j else a for j, a in enumerate(other)]
            if other == args:
                continue
            answer, valid = outcome(correct, other)
            if not valid or (finished and answer != want):
                continue
            if outcome(buggy, other) == (answer, True):
                return other, args, want if finished else None
    return None


def bug_lines(name):
    """Line numbers of the bug. For a missing line, the lines on both sides of the gap."""
    def code(package):
        text = (QUIX / package / f"{name}.py").read_text(encoding="utf8")
        return [l.rstrip() for l in text.split('"""')[0].splitlines()]

    a, b = code("python_programs"), code("correct_python_programs")
    lines = set()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        changed = a[i1:i2] + b[j1:j2]
        if op != "equal" and any(l.strip() for l in changed):
            lines |= set(range(i1 + 1, i2 + 1)) if i2 > i1 else {i1, i1 + 1}
    return lines


def main():
    rows = []
    for path in sorted((QUIX / "json_testcases").glob("*.json")):
        name = path.stem
        tests = [json.loads(l)[0] for l in path.read_text().splitlines() if l.strip()]
        tests = [t if isinstance(t, list) else [t] for t in tests]
        buggy, correct = load("python_programs", name), load("correct_python_programs", name)
        pair = find_pair(buggy, correct, tests, random.Random(name))
        row = {"program": name, "bug": sorted(bug_lines(name))}
        rows.append(row)
        if pair is None:
            row["result"] = "no pair"
            print(f"{name:<28} no passing input with the same answer")
            continue
        good, bad, want = pair

        def check(args):
            answer = normal(call(buggy, args))
            assert want is None or answer == want

        row |= {"good": good, "bad": bad, "oracle": "same answer" if want is not None else "no crash"}
        try:
            report = explain(lambda: check(good), lambda: check(bad),
                             scope=in_quixbugs, max_steps=STEPS)
        except NoVerdict as e:
            row |= {"result": "no verdict", "reason": str(e)}
            print(f"{name:<28} no verdict: {e}")
            continue
        found = [l for _, l in report.lines]
        executed = [l for _, l in report.executed]
        _, good_points = _Tracer(in_quixbugs, STEPS).run(lambda: check(good), record=True)
        seen_in_good = {p[0][-1] for p in good_points}
        bug = set(row["bug"])
        row |= {
            "result": "hit" if bug & set(found) else "miss",
            "reported": len(found), "executed": len(executed), "runs": report.runs,
            "lines": found, "complete": report.complete,
            "only_in_failing": bool(bug & (set(executed) - seen_in_good)),
        }
        print(f"{name:<28} {row['result']:<5} bug {row['bug']} reported {found} "
              f"of {len(executed)} lines, {report.runs} runs")

    judged = [r for r in rows if r["result"] in ("hit", "miss")]
    hits = [r for r in judged if r["result"] == "hit"]
    share = sum(r["reported"] / r["executed"] for r in judged) / len(judged)
    summary = {
        "programs": len(rows),
        "no_pair": sum(r["result"] == "no pair" for r in rows),
        "no_verdict": sum(r["result"] == "no verdict" for r in rows),
        "judged": len(judged), "hits": len(hits),
        "share_of_executed_lines_reported": round(share, 3),
        "hits_by_lines_only_the_failing_run_executes": sum(r["only_in_failing"] for r in judged),
        "median_runs": sorted(r["runs"] for r in judged)[len(judged) // 2],
    }
    print(json.dumps(summary, indent=2))
    (HERE / "results.json").write_text(json.dumps({"summary": summary, "programs": rows}, indent=1))


if __name__ == "__main__":
    main()
