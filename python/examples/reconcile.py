"""Settlement reconciliation: what every fill of the last N rows did on
chain, plus queue depth. Run it from cron; alarm on failed > 0.

    python examples/reconcile.py
"""

from _config import SYMBOL, make_client

c = make_client()
summary = c.settlements_summary()
print("total:", summary["total"])
for s in summary["bySymbol"]:
    print(f"  {s['symbol']}: {s['counts']} unsettled={s['unsettledQuoteQty']}")

print("\nunsettled rows (pending/processing/retry):")
for st in ("pending", "processing", "retry"):
    for r in c.settlements(SYMBOL, status=st, limit=50):
        print(f"  {r['settlementStatus']:<10} attempts={r['attempts']} next={r['nextAttemptTime']} "
              f"{r['side']} {r['qty']}@{r['price']} order={r['orderId']} err={r['lastError']}")

failed = c.settlements(SYMBOL, status="failed", limit=50)
if failed:
    print(f"\n{len(failed)} FAILED rows — Rocky operations are alerted; do not re-quote this inventory:")
    for r in failed:
        print(f"  trade={r['tradeId']} {r['side']} {r['qty']}@{r['price']} err={r['lastError']}")

print("\nlast confirmed deliveries (verify cantonUpdateId on Canton Scan):")
for r in c.settlements(SYMBOL, status="confirmed", limit=5):
    print(f"  {r['tradeTime']} {r['side']} {r['qty']}@{r['price']} update={r['cantonUpdateId']}")
