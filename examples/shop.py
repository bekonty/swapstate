def invoice(rows, coupon):
    count = sum(qty for qty, _ in rows)
    total = sum(qty * price for qty, price in rows)
    rate = 0.1 if coupon else 0
    if count > 10:
        rate = rate + 10
    discount = total * rate
    return total - discount
