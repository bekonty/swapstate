"""Find which value caused a failure by swapping values between two runs."""

import contextlib
import copy
import io
import linecache
import math
import os
import reprlib
import sys
import sysconfig
import types
from collections import Counter
from dataclasses import asdict, dataclass, field

PASS, FAIL, OTHER = "pass", "fail", "other"

# Immutable values cannot be aliased in a way a program can observe by mutation.
_ATOMIC = (int, float, complex, str, bytes, bool, type(None), tuple, frozenset, range,
           type, types.FunctionType, types.BuiltinFunctionType)
_OPAQUE = (types.ModuleType, type, types.FunctionType, types.BuiltinFunctionType,
           types.MethodType)
_SKIP_DIRS = tuple(
    os.path.normcase(p) + os.sep
    for p in {sysconfig.get_path("stdlib"), sysconfig.get_path("purelib"), os.path.dirname(__file__)}
)


class NoVerdict(Exception):
    """The experiment cannot say anything about this pair of runs."""


class _StepLimit(BaseException):
    """Raised inside a run that executes far more lines than expected."""


class _Budget(Exception):
    pass


@dataclass
class Suspect:
    name: str
    good: str
    bad: str
    outcome: str


@dataclass
class Link:
    """One cause in the chain. `lines` are where the failure moved to this cause."""

    cause: tuple[str, ...]
    good: tuple[str, ...]
    bad: tuple[str, ...]
    lines: list[tuple[str, int]]
    at: tuple[str, int]
    suspects: list[Suspect]


@dataclass
class Report:
    failure: str
    failed_at: tuple[str, int]
    links: list[Link] = field(default_factory=list)
    last_lines: list[tuple[str, int]] = field(default_factory=list)
    runs: int = 0
    executed: list[tuple[str, int]] = field(default_factory=list)
    complete: bool = True

    @property
    def lines(self):
        """Distinct source lines where the failure changed hands, in order."""
        found = [line for link in self.links for line in link.lines]
        return list(dict.fromkeys(found + self.last_lines))

    def to_dict(self):
        return asdict(self) | {"lines": self.lines}

    def __str__(self):
        out = [f"swapstate: {self.failure}", ""]
        for link in self.links:
            for file, line in link.lines:
                out.append(f"    {_where(file, line):<24} {_source(file, line)}")
            if link.lines:
                out.append("        |")
            for name, good, bad in zip(link.cause, link.good, link.bad):
                out.append(f"  {name} = {bad}   (with {good} the failure is gone)")
            out.append("        |")
        for file, line in self.last_lines:
            out.append(f"    {_where(file, line):<24} {_source(file, line)}")
        out.append("        |")
        out.append(f"  {self.failure}")
        out.append("")
        out.append(f"{len(self.lines)} of {len(self.executed)} executed lines carry the failure. "
                   f"{self.runs} runs.")
        if not self.complete:
            out.append("The run budget ended before the chain did.")
        return "\n".join(out)


def _where(file, line):
    return f"{os.path.basename(file)}:{line}"


def _source(file, line):
    return linecache.getline(file, line).strip()


_repr = reprlib.Repr(maxstring=60, maxother=60, maxlist=8, maxdict=6)


def _show(value):
    try:
        return _repr.repr(value)
    except Exception:
        return f"<{type(value).__name__}>"


def default_scope(code):
    """Trace project code: not the standard library, installed packages or swapstate."""
    name = code.co_filename
    if name.startswith("<"):  # generated code, such as dataclass methods
        return False
    return not os.path.normcase(os.path.abspath(name)).startswith(_SKIP_DIRS)


def _same(a, b, seen=None):
    """Structural equality that also works for objects without __eq__."""
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    seen = set() if seen is None else seen
    if (id(a), id(b)) in seen:
        return True
    seen.add((id(a), id(b)))
    if isinstance(a, float):
        return a == b or (math.isnan(a) and math.isnan(b))
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y, seen) for x, y in zip(a, b))
    if isinstance(a, dict):
        return list(a) == list(b) and all(_same(a[k], b[k], seen) for k in a)
    if type(a).__eq__ is object.__eq__ and hasattr(a, "__dict__"):
        return _same(vars(a), vars(b), seen)
    try:
        return bool(a == b)
    except Exception:  # for example a half-built object
        if hasattr(a, "__dict__"):
            return _same(vars(a), vars(b), seen)
        return _show(a) == _show(b)


def _slots(frames):
    """Yield (slot, name, value) for every variable on the stack, innermost frame first.

    A slot is (frame index, local name, attribute or None).
    """
    for i in reversed(range(len(frames))):
        func = frames[i].f_code.co_name
        for name, value in list(frames[i].f_locals.items()):
            if isinstance(value, _OPAQUE):
                continue
            yield (i, name, None), f"{func}.{name}", value
            attrs = getattr(value, "__dict__", None)
            if isinstance(attrs, dict):
                for attr, item in list(attrs.items()):
                    if not isinstance(item, _OPAQUE):
                        yield (i, name, attr), f"{func}.{name}.{attr}", item


def _copy(value, memo):
    """deepcopy, except that bare object() sentinels stay themselves: code tests them with `is`."""
    table = copy._deepcopy_dispatch
    before = table.get(object)
    table[object] = lambda x, memo: x
    try:
        return copy.deepcopy(value, memo)
    finally:
        if before is None:
            del table[object]
        else:
            table[object] = before


@dataclass
class _State:
    names: dict
    values: dict
    groups: list


def _snapshot(frames):
    """Copy the variables on the stack. One memo keeps shared objects shared."""
    memo, names, values, groups = {}, {}, {}, {}
    for slot, name, value in _slots(frames):
        try:
            values[slot] = _copy(value, memo)
        except Exception:  # files, locks, generators: not swappable
            continue
        names[slot] = name
        key = slot if isinstance(value, _ATOMIC) else id(value)
        groups.setdefault(key, []).append(slot)
    return _State(names, values, list(groups.values()))


def _write(frames, swaps):
    memo = {}
    for slots, value in swaps:
        value = _copy(value, memo)
        for i, name, attr in slots:
            if attr is None:
                frames[i].f_locals[name] = value
            else:
                object.__setattr__(frames[i].f_locals[name], attr, value)


class _Tracer:
    """Runs a case, numbering line events and acting on one chosen point."""

    def __init__(self, scope, limit):
        self.scope, self.limit, self.in_scope = scope, limit, {}
        # Every call stack gets a small number, the same in all runs, so that comparing points
        # costs the same at any recursion depth.
        self.stacks = {}

    def run(self, case, at=(), act=None, record=False):
        seen, points = Counter(), []
        # Frames stay here until the run ends. Releasing them in their own return event went with
        # more frequent interpreter hangs on CPython 3.13.1 (see Known issue in the README).
        callers = {}
        steps = 0
        locating = record or at

        def wanted(code):
            if code not in self.in_scope:
                self.in_scope[code] = code.co_name[0] != "<" and self.scope(code)
            return self.in_scope[code]

        def on_call(frame, event, arg):
            if not wanted(frame.f_code):
                return None
            caller = 0
            if locating:
                f = frame.f_back
                while f is not None and f is not base:
                    if f in callers:
                        key = (callers[f], f.f_code, f.f_lineno)
                        caller = self.stacks.setdefault(key, len(self.stacks) + 1)
                        break
                    f = f.f_back
                callers[frame] = caller

            def on_line(frame, event, arg):
                nonlocal steps
                if event == "line":
                    steps += 1
                    if steps > self.limit:
                        raise _StepLimit
                    if not locating:
                        return on_line
                    where = (caller, frame.f_code, frame.f_lineno)
                    seen[where] += 1
                    point = (where, seen[where])
                    if record:
                        points.append(point)
                    if point in at:
                        stack, f = [], frame
                        while f is not None and f is not base:
                            if f in callers:
                                stack.append(f)
                            f = f.f_back
                        act(point, stack[::-1])
                return on_line

            return on_line

        base = sys._getframe()
        previous = sys.gettrace()
        error = None
        with contextlib.redirect_stdout(io.StringIO()):
            sys.settrace(on_call)
            try:
                case()
            except (Exception, _StepLimit) as e:
                error = e
            finally:
                sys.settrace(previous)
        return error, points


def _signature(error):
    if error is None:
        return None
    if isinstance(error, _StepLimit):
        return ("endless loop",)
    tb = error.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    return type(error), tb.tb_frame.f_code.co_filename, tb.tb_lineno


class _Experiment:
    def __init__(self, good, bad, scope, max_runs, max_steps):
        self.good, self.bad, self.max_runs = good, bad, max_runs
        self.runs = 0
        self.tracer = _Tracer(scope, max_steps)
        self.states = {}

        error, good_points = self._run(good, record=True)
        if error is not None:
            raise NoVerdict(f"the passing case fails too: {error!r}")
        self.error, self.bad_points = self._run(bad, record=True)
        if self.error is None:
            raise NoVerdict("the failing case passes")
        self.signature = _signature(self.error)
        again, points = self._run(bad, record=True)
        if _signature(again) != self.signature or points != self.bad_points:
            raise NoVerdict("the failing case does not repeat exactly, so a swap proves nothing")
        # A swap may lengthen a run, but not without bound.
        self.tracer.limit = min(max_steps, 10 * max(len(good_points), len(self.bad_points)) + 1000)
        shared = set(good_points)
        self.index = [i for i, p in enumerate(self.bad_points) if p in shared]
        if not self.index:
            raise NoVerdict("the two cases share no code to compare")

    def _run(self, case, **kw):
        if self.runs >= self.max_runs:
            raise _Budget
        self.runs += 1
        return self.tracer.run(case, **kw)

    def candidates(self, n, ahead=1):
        """Differing variables at shared point n: [(slots, name, good, bad)].

        `ahead` points are captured in the same two runs.
        """
        if n not in self.states:
            points = {self.bad_points[self.index[i]]: i
                      for i in range(n, min(n + ahead, len(self.index)))}
            states = []
            for case in (self.good, self.bad):
                states.append({})
                self._run(case, at=points,
                          act=lambda point, frames: states[-1].update({point: _snapshot(frames)}))
            for point, i in points.items():
                self.states[i] = self._differences(states[0][point], states[1][point])
        return self.states[n]

    @staticmethod
    def _differences(good, bad):
        found = []
        for slots in bad.groups:
            slots = [s for s in slots if s in good.values]
            if slots and not _same(good.values[slots[0]], bad.values[slots[0]]):
                s = slots[0]
                found.append((slots, bad.names[s], good.values[s], bad.values[s]))
        return found

    def swap(self, n, chosen):
        point = self.bad_points[self.index[n]]
        error, _ = self._run(
            self.bad, at=(point,),
            act=lambda _, frames: _write(frames, [(c[0], c[2]) for c in chosen]))
        if error is None:
            return PASS
        return FAIL if _signature(error) == self.signature else OTHER

    def cause(self, n):
        """Smallest set of swaps found that removes the failure at point n."""
        found = self.candidates(n)
        # Attributes are tried before the object that holds them: the narrower claim wins.
        order = sorted(found, key=lambda c: c[0][0][2] is None)
        outcomes = {c[1]: self.swap(n, [c]) for c in order}
        suspects = [Suspect(c[1], _show(c[2]), _show(c[3]), outcomes[c[1]]) for c in found]
        single = [c for c in order if outcomes[c[1]] == PASS]
        if single:
            return [single[0]], suspects
        if len(found) > 1 and self.swap(n, found) == PASS:
            return self._ddmin(n, found), suspects
        return None, suspects

    def _ddmin(self, n, items):
        parts = 2
        while len(items) > 1:
            size = math.ceil(len(items) / parts)
            chunks = [items[i:i + size] for i in range(0, len(items), size)]
            for chunk in chunks:
                rest = [c for c in items if c not in chunk]
                if len(chunks) > 2 and self.swap(n, chunk) == PASS:
                    items, parts = chunk, 2
                    break
                if rest and self.swap(n, rest) == PASS:
                    items, parts = rest, max(parts - 1, 2)
                    break
            else:
                if size == 1:
                    break
                parts = min(len(items), parts * 2)
        return items

    def holds(self, n, names):
        chosen = [c for c in self.candidates(n) if c[1] in names]
        return len(chosen) == len(names) and self.swap(n, chosen) == PASS

    def last_held(self, n, names):
        """Last point from n on where swapping `names` still removes the failure."""
        low, high = n, len(self.index)
        while high - low > 1:
            mid = (low + high) // 2
            if self.holds(mid, names):
                low = mid
            else:
                high = mid
        return low

    def lines(self, start, stop):
        """Source lines the failing run executed between two shared points."""
        begin = self.index[start]
        end = self.index[stop] if stop < len(self.index) else len(self.bad_points)
        return list(dict.fromkeys(_line(p) for p in self.bad_points[begin:end]))


def _line(point):
    _, code, line = point[0]
    return code.co_filename, line


def closest(bad, goods, *, scope=default_scope, max_steps=200_000):
    """Indexes of `goods`, the case that runs most like `bad` first.

    The more points two runs share, the more places there are to compare them.
    """
    tracer = _Tracer(scope, max_steps)
    target = set(tracer.run(bad, record=True)[1])

    def likeness(good):
        error, points = tracer.run(good, record=True)
        return len(target & set(points)) / (len(target | set(points)) or 1) if error is None else -1

    scores = [likeness(g) for g in goods]
    return sorted(range(len(goods)), key=lambda i: -scores[i])


def explain(good, bad, *, scope=default_scope, max_runs=2000, max_steps=200_000):
    """Explain why `bad()` raises when `good()` does not.

    Both are callables without arguments that run the same code on different input.
    Raises NoVerdict when the pair cannot be compared.
    """
    try:
        lab = _Experiment(good, bad, scope, max_runs, max_steps)
    except _Budget:
        raise NoVerdict("max_runs is too small to start") from None

    if isinstance(lab.error, _StepLimit):
        failure = f"still running after {max_steps} lines"
        failed_at = _line(lab.bad_points[-1])
    else:
        failure = f"{type(lab.error).__name__}: {lab.error}".split("\n")[0].rstrip(": ")
        failed_at = lab.signature[1:]
    report = Report(failure, failed_at,
                    executed=list(dict.fromkeys(map(_line, lab.bad_points))))
    n, came_from, misses = 0, None, 0
    try:
        while n < len(lab.index):
            found = lab.candidates(n, ahead=50)
            # After a miss one swap of everything tells whether a closer look can pay off.
            if not found or (misses and lab.swap(n, found) != PASS):
                chosen = None
            else:
                chosen, suspects = lab.cause(n)
            if chosen is None:
                misses += bool(found)
                if not report.links and misses == 25:
                    break
                n += 1
                continue
            misses = 0
            report.links.append(Link(
                cause=tuple(c[1] for c in chosen),
                good=tuple(_show(c[2]) for c in chosen),
                bad=tuple(_show(c[3]) for c in chosen),
                lines=[] if came_from is None else lab.lines(came_from, n),
                at=_line(lab.bad_points[lab.index[n]]),
                suspects=suspects))
            came_from = lab.last_held(n, {c[1] for c in chosen})
            n = came_from + 1
        if came_from is not None:
            report.last_lines = lab.lines(came_from, len(lab.index))
    except _Budget:
        report.complete = False
    if not report.links:
        raise NoVerdict(
            "the run budget ended before any cause was found" if not report.complete else
            "swapping every variable that differs does not remove the failure. "
            "The two cases probably expect different results")
    report.runs = lab.runs
    return report
