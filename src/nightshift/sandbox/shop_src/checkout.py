"""Checkout handler of the sandbox shop.

This file is the deployable unit: the deployer copies it into a release
directory and the API process loads it from there. Releases differ only in the
contents of this directory, so a release diff is a real diff of real code.
"""

PRICES = {
    "TEE-01": {"unit_amount": 499, "name": "Fest T-shirt"},
    "MUG-02": {"unit_amount": 249, "name": "Fest mug"},
    "CAP-03": {"unit_amount": 349, "name": "Fest cap"},
}

LOYALTY_DISCOUNT = 50


def order_total(sku, qty):
    price = PRICES[sku]
    return price["unit_amount"] * qty


def handle_checkout(ctx, body):
    sku = body.get("sku")
    qty = int(body.get("qty", 1))
    customer = int(body.get("customer_id", 0))
    if sku not in PRICES or qty < 1:
        return 400, {"error": "unknown sku or bad quantity"}

    total = order_total(sku, qty)
    recent = ctx.db("recent_orders", customer_id=customer)["rows"]
    if len(recent) >= 5:
        total -= LOYALTY_DISCOUNT

    recs = []
    if ctx.flag("CHECKOUT_RECS"):
        recs = ctx.recs(sku)

    ctx.pay(customer, total)
    order = ctx.db("insert_order", customer_id=customer, sku=sku, amount=total)
    return 200, {"order_id": order["id"], "total": total, "recs": recs}
