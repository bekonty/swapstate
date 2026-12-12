import random

import pytest

from swapstate import NoVerdict, closest, explain


def line_of(func, text):
    import inspect

    lines, start = inspect.getsourcelines(func)
    return next(start + i for i, l in enumerate(lines) if text in l)


def only(*funcs):
    codes = {f.__code__ for f in funcs}
    return lambda code: code in codes


def check(func, good, bad, *more):
    return explain(lambda: func(*good), lambda: func(*bad), scope=only(func, *more))


def reported(report):
    return [line for _, line in report.lines]


def parse(rows):
    out = []
    for row in rows:
        name, qty, price = row.split(",")
        out.append((name, int(qty), float(price)))
    return out


def invoice(rows, coupon):
    items = parse(rows)
    count = sum(q for _, q, _ in items)
    total = sum(q * p for _, q, p in items)
    rate = 0.1 if coupon else 0
    if count > 10:
        rate = rate + 10  # bug
    discount = total * rate
    due = total - discount
    assert due >= 0
    return due


def test_chain_leads_through_the_bug():
    r = check(invoice, (["pen,2,1.5"], "X"), (["pen,12,1.5"], ""))
    assert [l.cause[0].split(".")[1] for l in r.links] == [
        "rows", "items", "count", "rate", "discount", "due"]
    assert line_of(invoice, "# bug") in reported(r)
    assert r.links[0].lines == []
    assert r.complete


def test_innocent_difference_is_cleared():
    r = check(invoice, (["pen,2,1.5"], "X"), (["pen,12,1.5"], ""))
    outcomes = {s.name: s.outcome for s in r.links[0].suspects}
    assert outcomes == {"invoice.rows": "pass", "invoice.coupon": "fail"}


def test_follows_the_failure_into_a_call():
    r = check(invoice, (["pen,2,1.5"], ""), (["pen,12,1.5"], ""), parse)
    causes = [l.cause[0] for l in r.links]
    assert any(c.startswith("parse.") for c in causes)
    assert causes[-1] == "invoice.due"
    assert line_of(invoice, "# bug") in reported(r)


def needs_both(a, b):
    c = 0
    assert a + b < 10
    return c


def test_joint_cause_needs_both_variables():
    r = check(needs_both, (0, 0), (10, 10))
    assert set(r.links[0].cause) == {"needs_both.a", "needs_both.b"}


class Account:
    def __init__(self, balance, owner):
        self.balance = balance
        self.owner = owner

    def withdraw(self, amount):
        self.balance -= amount
        assert self.balance >= 0


def test_names_the_attribute_not_the_object():
    r = explain(lambda: Account(50, "a").withdraw(10), lambda: Account(5, "b").withdraw(10),
                scope=only(Account.withdraw))
    assert r.links[0].cause == ("withdraw.self.balance",)


def aliased(n):
    a = [n]
    b = a
    b.append(0)
    x = len(a)
    assert a[0] < 5 and b[0] < 5 and x


def test_aliases_are_swapped_together():
    r = check(aliased, (1,), (9,))
    assert all(len(l.cause) == 1 for l in r.links)


def countdown(n, step):
    while n != 0:
        n -= step
    return n


def test_endless_loop_is_a_failure():
    r = explain(lambda: countdown(4, 2), lambda: countdown(5, 2),
                scope=only(countdown), max_steps=500)
    assert r.links[0].cause == ("countdown.n",)
    assert "still running" in r.failure


MISSING = object()


def lookup(key, default=MISSING):
    table = {"a": 1}
    value = table.get(key, MISSING)
    if value is MISSING:
        value = default
    assert value is not MISSING


def test_sentinels_keep_their_identity():
    r = check(lookup, ("a",), ("b",))
    assert {s.name for l in r.links for s in l.suspects} <= {"lookup.key", "lookup.value"}
    assert r.links[0].cause == ("lookup.key",)


class Ledger(dict):
    def __init__(self, amount):
        self.ready = 0
        self.amount = amount
        self.ready = 1
        assert self.amount < 10

    def __eq__(self, other):
        raise RuntimeError("not ready")


def test_objects_that_refuse_comparison_are_compared_by_content():
    r = explain(lambda: Ledger(1), lambda: Ledger(99), scope=only(Ledger.__init__))
    assert {s.name for s in r.links[0].suspects} == {"__init__.amount"}


def down(n, limit):
    if n == 0:
        assert limit < 5
        return
    down(n - 1, limit)


def test_deep_recursion():
    r = check(down, (300, 1), (300, 9))
    assert r.links[0].cause == ("down.limit",)


def test_closest_prefers_the_similar_run():
    cases = [lambda n=n: countdown(n, 1) for n in (0, 1, 8)]
    assert closest(lambda: countdown(9, 1), cases, scope=only(countdown)) == [2, 1, 0]


def test_inputs_are_not_changed():
    rows = ["pen,12,1.5"]
    check(invoice, (["pen,2,1.5"], ""), (rows, ""))
    assert rows == ["pen,12,1.5"]


def double(x):
    y = x + x
    return y + 1  # bug


def test_different_expectations_give_no_verdict():
    def good():
        assert double(0) == 1

    def bad():
        assert double(2) == 4

    with pytest.raises(NoVerdict, match="expect different results"):
        explain(good, bad, scope=only(double))


def test_bug_in_the_returned_expression_is_reported():
    def even_total(x):
        assert double(x) % 4 == 1

    r = explain(lambda: even_total(2), lambda: even_total(3), scope=only(double))
    assert line_of(double, "# bug") in reported(r)


def test_shared_prefix_without_differences_is_skipped():
    def late(get):
        a = 1
        b = a + 1
        value = get()
        assert value < b

    r = check(late, (lambda: 0,), (lambda: 7,))
    assert r.links[0].cause == ("late.value",)


def test_random_failure_gives_no_verdict():
    def noisy(n):
        for _ in range(random.randrange(1000)):
            pass
        assert n

    with pytest.raises(NoVerdict, match="repeat"):
        check(noisy, (1,), (0,))


def test_both_pass_or_both_fail():
    with pytest.raises(NoVerdict, match="passes"):
        check(needs_both, (0, 0), (0, 1))
    with pytest.raises(NoVerdict, match="fails too"):
        check(needs_both, (9, 9), (9, 8))


def test_budget_is_respected():
    r = explain(lambda: invoice(["a,2,1"], ""), lambda: invoice(["a,12,1"], ""),
                scope=only(invoice), max_runs=12)
    assert r.runs <= 12 and not r.complete


def test_text_report():
    text = str(check(invoice, (["pen,2,1.5"], "X"), (["pen,12,1.5"], "")))
    assert "invoice.count = 12   (with 2 the failure is gone)" in text
    assert "rate = rate + 10" in text
