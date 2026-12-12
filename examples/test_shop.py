"""One of these tests fails on purpose: pytest examples --swapstate"""

import pytest
from shop import invoice


@pytest.mark.parametrize("rows, coupon", [
    ([(2, 1.5), (1, 9)], True),
    ([(12, 1.5), (1, 9)], False),
])
def test_invoice_is_never_negative(rows, coupon):
    assert invoice(rows, coupon) >= 0
