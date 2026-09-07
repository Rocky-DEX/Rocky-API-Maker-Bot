"""First contact with the Spot API: public data, signed account read, one
resting order placed and cancelled, fills and settlement state.

    python examples/quickstart.py
"""

from decimal import Decimal

from _config import SYMBOL, make_client
from rocky_spot import RockyError

c = make_client()
print("clock offset ms:", c.clock_offset_ms)

f = c.symbol_filters(SYMBOL)
print("filters:", f)

book = c.depth(SYMBOL, limit=5)
best_bid = Decimal(book["bids"][0][0]) if book["bids"] else None
print("best bid:", best_bid, "best ask:", book["asks"][0][0] if book["asks"] else None)

acct = c.account()
print("segment:", acct.get("settlement"), "canTrade:", acct["canTrade"])
for b in acct["balances"]:
    if b["free"] != "0" or b["locked"] != "0":
        print(f"  {b['asset']}: free={b['free']} locked={b['locked']}")

if best_bid is None:
    raise SystemExit("empty book; nothing to quote against")

# A bid 20% under the market, sized just above minNotional, so it rests.
tick, step = Decimal(f["tickSize"]), Decimal(f["stepSize"])
price = (best_bid * Decimal("0.8") // tick) * tick
qty = (Decimal(f["minNotional"]) / price * Decimal("1.05") // step + 1) * step
qty = max(qty, Decimal(f["minQty"]))
ack = c.place_order(SYMBOL, "BUY", str(qty), str(price), client_order_id="quickstart-1")
print("placed:", ack["orderId"], ack["status"], "order-count-1m:", c.order_count_1m)

print("open:", [o["orderId"] for o in c.open_orders(SYMBOL)])
try:
    print("cancel:", c.cancel_order(SYMBOL, ack["orderId"])["status"])
except RockyError as e:
    if not e.unknown_order:
        raise
    print("order already gone (filled or cancelled)")

print("last fills:")
for t in c.my_trades(SYMBOL, limit=5):
    print(f"  {t['time']} {'BUY' if t['isBuyer'] else 'SELL'} {t['qty']}@{t['price']} order={t.get('orderId')} settlement={t['settlementStatus']}")

print("settlement summary:", c.settlements_summary(SYMBOL)["total"])
print("used weight 1m:", c.used_weight_1m)
