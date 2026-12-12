import pytest

pytest_plugins = "pytester"


@pytest.fixture
def project(pytester):
    pytester.makepyfile(shop="""
        def price(qty, vip):
            rate = 0.1 if vip else 0
            if qty > 10:
                rate = rate + 10
            return qty * 5 * (1 - rate)
    """)
    return pytester


def run(project, *args):
    return project.runpytest_subprocess("-p", "no:cacheprovider", *args)


def test_explains_a_parametrized_failure(project):
    project.makepyfile("""
        import pytest
        from shop import price

        @pytest.mark.parametrize("qty, vip", [(1, True), (20, False)])
        def test_price(qty, vip):
            assert price(qty, vip) >= 0
    """)
    out = run(project, "--swapstate")
    out.assert_outcomes(passed=1, failed=1)
    out.stdout.fnmatch_lines([
        "*swapstate: *test_price?20-False?*",
        "compared with *test_price?1-True?*",
        "*price.qty = 20   (with 1 the failure is gone)*",
        "*rate = rate + 10*",
        "*price.rate = 10 *",
    ])


def test_fixtures_are_fresh_in_every_run(project):
    project.makepyfile("""
        import pytest
        from shop import price

        @pytest.fixture
        def cart():
            return []

        @pytest.mark.parametrize("qty", [1, 20])
        def test_price(cart, qty):
            cart.append(qty)
            assert len(cart) == 1
            assert price(*cart, False) >= 0
    """)
    run(project, "--swapstate").stdout.fnmatch_lines(["*price.qty = 20 *"])


def test_chosen_partner(project):
    project.makepyfile("""
        from shop import price
        def test_a(): assert price(1, True) >= 0
        def test_b(): assert price(2, True) >= 0
        def test_c(): assert price(20, True) >= 0
    """)
    out = run(project, "--swapstate-good", "test_chosen_partner.py::test_b")
    out.stdout.fnmatch_lines(["*price.qty = 20   (with 2 the failure is gone)*"])


def test_says_when_there_is_nothing_to_compare(project):
    project.makepyfile("""
        from shop import price
        def test_c(): assert price(20, True) >= 0
    """)
    run(project, "--swapstate").stdout.fnmatch_lines(["no verdict: no passing test*"])


def test_silent_without_the_flag(project):
    project.makepyfile("def test_x(): assert False")
    run(project).stdout.no_fnmatch_line("*swapstate:*")
