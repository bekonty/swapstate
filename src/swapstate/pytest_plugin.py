"""pytest --swapstate: explain failed tests by swapping in state from passing ones."""

import pytest

from .core import NoVerdict, closest, default_scope, explain

_error = pytest.StashKey()
_passed = pytest.StashKey()


def pytest_addoption(parser):
    group = parser.getgroup("swapstate")
    group.addoption("--swapstate", action="store_true",
                    help="explain each failed test by comparing it with a passing one")
    group.addoption("--swapstate-good", metavar="NODEID",
                    help="compare with this passing test instead of choosing one")
    group.addoption("--swapstate-runs", type=int, default=2000, metavar="N",
                    help="most test runs to spend on one failure (default: 2000)")


def pytest_configure(config):
    if config.getoption("swapstate") or config.getoption("swapstate_good"):
        config.pluginmanager.register(_Explainer(config), "swapstate-explainer")


class _Explainer:
    def __init__(self, config):
        self.config = config
        self.results = []

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if report.when == "setup":
            item.stash[_error] = None
            item.stash[_passed] = False
        if call.excinfo and report.failed and item.stash.get(_error, None) is None:
            item.stash[_error] = call.excinfo.value
        if report.when == "call":
            item.stash[_passed] = report.passed
        return report

    @pytest.hookimpl(wrapper=True)
    def pytest_runtestloop(self, session):
        result = yield
        passed = [i for i in session.items if i.stash.get(_passed, False)]
        failed = [i for i in session.items
                  if i.stash.get(_error, None) is not None and not i.stash[_passed]]
        for item in failed:
            self.results.append((item.nodeid, *self._explain(item, passed)))
        return result

    def _partners(self, item, passed):
        wanted = self.config.getoption("swapstate_good")
        if wanted:
            return [i for i in passed if i.nodeid == wanted]

        def distance(other):
            same_test = getattr(other, "originalname", None) == getattr(item, "originalname", None)
            return not (same_test and other.path == item.path)

        near = sorted((i for i in passed if i.path == item.path), key=distance)[:20]
        order = closest(lambda: _rerun(item), [lambda i=i: _rerun(i) for i in near], scope=_scope)
        return [near[i] for i in order[:5]]

    def _explain(self, item, passed):
        partners = self._partners(item, passed)
        if not partners:
            return None, "no passing test to compare with"
        reason = None
        for partner in partners:
            try:
                return partner.nodeid, explain(
                    lambda: _rerun(partner), lambda: _rerun(item), scope=_scope,
                    max_runs=self.config.getoption("swapstate_runs"))
            except NoVerdict as e:
                reason = reason or str(e)
        return None, reason

    def pytest_terminal_summary(self, terminalreporter):
        for nodeid, partner, result in self.results:
            terminalreporter.section(f"swapstate: {nodeid}")
            if partner is None:
                terminalreporter.write_line(f"no verdict: {result}")
            else:
                terminalreporter.write_line(f"compared with {partner}")
                terminalreporter.write_line(str(result))


def _scope(code):
    # Two different tests share no lines, so their own frames cannot be compared.
    return default_scope(code) and not code.co_name.startswith("test")


def _rerun(item):
    """Run one test again with fresh fixtures, raising its error if it fails."""
    from _pytest.runner import runtestprotocol

    runtestprotocol(item, log=False, nextitem=None)
    if item.stash[_error] is not None:
        raise item.stash[_error]
