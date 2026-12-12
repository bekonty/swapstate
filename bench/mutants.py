"""Measure swapstate on larger code: random one-line bugs in standard library parsers.

    python bench/mutants.py [seed]

A mutant changes one operator, comparison or constant in a module, chosen by a seeded generator.
Inputs come from a small random grammar per module. A mutant counts when some input fails and
another input passes under the same expectation (see bench/run.py). Nothing is picked by hand.
"""

import ast
import importlib.util
import json
import random
import sys
import types
from pathlib import Path

from swapstate import NoVerdict, closest, explain
from swapstate.core import _Tracer

STEPS = 5_000
PER_MODULE = 20
INPUTS = 150


def words(r):
    out = []
    for _ in range(r.randint(1, 9)):
        out += [r.choice(["a", "to", "cat", "well-known", "horse", "x" * 14]), r.choice([" ", " ", "  ", "\t", "\n"])]
    return "".join(out)


def shell(r):
    return "".join(r.choice(["ab", "c", "'a b'", '"a b"', "a\\ b", " ", " ", "  ", "\\c", '"c"', "''"])
                   for _ in range(r.randint(1, 7)))


def ini(r):
    lines = []
    for section in r.sample(["[a]", "[b]"], r.randint(1, 2)):
        lines.append(section)
        for key in r.sample("xyz", r.randint(0, 3)):
            lines.append(f"{key}{r.choice(['=', ' = ', ': '])}{r.choice(['1', '2', ''])}{r.choice(['', '  '])}")
            lines += r.choice([[], [], ["# note"], [""], ["  more"]])
    return "\n".join(lines)


def js(r, depth=0):
    s = lambda: r.choice(["", "", " ", "\n"])
    kind = r.randrange(7 if depth < 2 else 4)
    if kind < 4:
        return r.choice(["1", "true", "null", '"a"', '"a\\n"', '"\\u0061"', "-2.5"])
    if kind < 6:
        return "[" + ",".join(s() + js(r, depth + 1) + s() for _ in range(r.randint(0, 3))) + s() + "]"
    return "{" + ",".join(f'{s()}"{k}"{s()}:{s()}{js(r, depth + 1)}{s()}' for k in r.sample("pq", r.randint(0, 2))) + "}"


def url(r):
    base = r.choice(["http://h/a/b", "http://h/a/b/", "HTTP://h/a/b;p?q#f", "http://h", "//h/a"])
    return base, r.choice(["", "c", "./c", "../c", "../../c", "/c", "?x", "#y", "//g", "c/../d", "c/./d", "http:c"])


def run_json(m, text):
    import json.scanner
    d = m.JSONDecoder()
    d.parse_string = m.py_scanstring
    d.scan_once = json.scanner.py_make_scanner(d)
    return d.decode(text)


def run_ini(m, text):
    p = m.ConfigParser()
    p.read_string(text)
    return {s: dict(p[s]) for s in p.sections()}


SUBJECTS = {
    "textwrap": (words, lambda m, x: m.wrap(x, 12)),
    "shlex": (shell, lambda m, x: m.split(x)),
    "configparser": (ini, run_ini),
    "json.decoder": (js, run_json),
    "urllib.parse": (url, lambda m, x: m.urljoin(*x)),
}

SWAPS = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq,
         ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot,
         ast.IsNot: ast.Is, ast.Add: ast.Sub, ast.Sub: ast.Add, ast.And: ast.Or, ast.Or: ast.And}


def sites(tree):
    for func in ast.walk(tree):
        if isinstance(func, ast.FunctionDef):
            for node in ast.walk(func):
                if isinstance(node, ast.Compare) and type(node.ops[0]) in SWAPS:
                    yield node.lineno, lambda n=node: n.ops.__setitem__(0, SWAPS[type(n.ops[0])]())
                elif isinstance(node, (ast.BinOp, ast.BoolOp, ast.AugAssign)) and type(node.op) in SWAPS:
                    yield node.lineno, lambda n=node: setattr(n, "op", SWAPS[type(n.op)]())
                elif isinstance(node, ast.Constant) and type(node.value) is int:
                    yield node.lineno, lambda n=node: setattr(n, "value", n.value + 1)
                elif isinstance(node, ast.Constant) and type(node.value) is bool:
                    yield node.lineno, lambda n=node: setattr(n, "value", not n.value)


def build(name, site=None):
    path = importlib.util.find_spec(name).origin
    tree = ast.parse(Path(path).read_text(encoding="utf8"))
    line = None
    if site is not None:
        line, change = list(sites(tree))[site]
        change()
    module = types.ModuleType("mutant_" + name.replace(".", "_"))
    sys.modules[module.__name__] = module
    exec(compile(tree, "mutant:" + name, "exec"), module.__dict__)
    return module, line


def in_mutant(code):
    return code.co_filename.startswith("mutant:")


def outcome(func, module, x):
    box = []
    error, points = _Tracer(in_mutant, STEPS).run(lambda: box.append(func(module, x)))
    return (box[0], True) if error is None and box else (None, False)


def pair(func, good_module, bad_module, inputs):
    """The passing input that runs most like the first failing input that has one."""
    rows = []
    for x in inputs:
        want, valid = outcome(func, good_module, x)
        if valid:
            got, finished = outcome(func, bad_module, x)
            rows.append((x, want, finished, finished and got == want))
    for x, want, finished, ok in rows:
        if ok:
            continue
        partners = [y for y, w, _, fine in rows if fine and (not finished or w == want)][:20]
        if partners:
            order = closest(lambda: func(bad_module, x),
                            [lambda y=y: func(bad_module, y) for y in partners],
                            scope=in_mutant, max_steps=STEPS)
            return partners[order[0]], x, finished, want
    return None


def main(seed="dev"):
    rows = []
    for name, (make, func) in SUBJECTS.items():
        rng = random.Random(name + seed)
        inputs = list(dict.fromkeys(make(rng) for _ in range(INPUTS)))
        original, _ = build(name)
        path = importlib.util.find_spec(name).origin
        order = list(range(len(list(sites(ast.parse(Path(path).read_text(encoding="utf8")))))))
        rng.shuffle(order)
        done = 0
        for site in order:
            if done == PER_MODULE:
                break
            try:
                mutant, bug = build(name, site)
            except Exception:
                continue
            found = pair(func, original, mutant, inputs)
            if not found:
                continue
            done += 1
            good, bad, same, want = found

            def check(x):
                answer = func(mutant, x)
                assert not same or answer == want

            row = {"module": name, "bug": bug, "good": good, "bad": bad}
            rows.append(row)
            try:
                report = explain(lambda: check(good), lambda: check(bad), scope=in_mutant,
                                 max_steps=STEPS, max_runs=1000)
            except NoVerdict as e:
                row |= {"result": "no verdict", "reason": str(e)}
                print(f"{name:<14} line {bug:<5} no verdict: {str(e)[:60]}", flush=True)
                continue
            lines = [l for _, l in report.lines]
            executed = [l for _, l in report.executed]
            _, points = _Tracer(in_mutant, STEPS).run(lambda: check(good), record=True)
            only = set(executed) - {p[0][-1] for p in points}
            row |= {"result": "hit" if bug in lines else "miss", "reported": len(lines),
                    "executed": len(executed), "ran": bug in executed, "runs": report.runs,
                    "links": len(report.links), "complete": report.complete,
                    "only": len(only), "only_hit": bug in only,
                    "both": len(only & set(lines)), "both_hit": bug in only & set(lines)}
            print(f"{name:<14} line {bug:<5} {row['result']:<5} {len(lines):>3} of {len(executed):>3} "
                  f"lines, {report.runs} runs", flush=True)

    judged = [r for r in rows if r["result"] != "no verdict"]
    mean = lambda key: round(sum(r[key] / r["executed"] for r in judged) / len(judged), 3)
    summary = {
        "mutants": len(rows), "no_verdict": len(rows) - len(judged), "judged": len(judged),
        "hits": sum(r["result"] == "hit" for r in judged), "share_reported": mean("reported"),
        "only_in_failing_run_hits": sum(r["only_hit"] for r in judged),
        "only_in_failing_run_share": mean("only"),
        "both_hits": sum(r["both_hit"] for r in judged), "both_share": mean("both"),
        "median_runs": sorted(r["runs"] for r in judged)[len(judged) // 2],
        "seed": seed, "python": sys.version.split()[0],
    }
    for name in SUBJECTS:
        mine = [r for r in judged if r["module"] == name]
        summary[name] = {"judged": len(mine), "hits": sum(r["result"] == "hit" for r in mine),
                         "share": round(sum(r["reported"] / r["executed"] for r in mine) / (len(mine) or 1), 3)}
    print(json.dumps(summary, indent=2))
    Path(__file__).with_name("mutants.json").write_text(
        json.dumps({"summary": summary, "mutants": rows}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
