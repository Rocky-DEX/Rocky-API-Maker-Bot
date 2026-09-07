"""A small two-sided quoter with the safety rails an external market maker
needs on Rocky: filters respected, cancel-all kill switch, inventory skew,
and a fill budget because every fill is a Canton transaction your validator
pays traffic for.

    python examples/market_maker.py

Environment (see .env.example): ROCKY_SYMBOL, MM_LEVELS, MM_SPREAD_BPS,
MM_STEP_BPS, MM_QUOTE_NOTIONAL, MM_REQUOTE_S, MM_MAX_FILLS_PER_HOUR,
MM_MAX_INVENTORY_BASE.

The reference price is the mid of the exchange book. Replace ``reference()``
with your own feed for real quoting; the structure stays the same.
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from _config import SYMBOL, WS_BASE, make_client
from rocky_spot import RockyError, StreamClient
from rocky_spot.ws import stream_name

LEVELS = int(os.environ.get("MM_LEVELS", "3"))
SPREAD_BPS = Decimal(os.environ.get("MM_SPREAD_BPS", "20"))
STEP_BPS = Decimal(os.environ.get("MM_STEP_BPS", "10"))
QUOTE_NOTIONAL = Decimal(os.environ.get("MM_QUOTE_NOTIONAL", "50"))
REQUOTE_S = float(os.environ.get("MM_REQUOTE_S", "5"))
MAX_FILLS_PER_HOUR = int(os.environ.get("MM_MAX_FILLS_PER_HOUR", "120"))
MAX_INVENTORY_BASE = Decimal(os.environ.get("MM_MAX_INVENTORY_BASE", "0.05"))


def q(value: Decimal, step: Decimal, rounding) -> Decimal:
    return (value / step).quantize(Decimal(1), rounding=rounding) * step


class Quoter:
    def __init__(self) -> None:
        self.c = make_client()
        f = self.c.symbol_filters(SYMBOL)
        self.tick, self.step = Decimal(f["tickSize"]), Decimal(f["stepSize"])
        self.min_qty, self.min_notional = Decimal(f["minQty"]), Decimal(f["minNotional"])
        info = self.c.exchange_info()
        sym = next(s for s in info["symbols"] if s["symbol"] == SYMBOL)
        self.base_asset, self.quote_asset = sym["baseAsset"], sym["quoteAsset"]
        self.mid: Decimal | None = None
        self.fill_times: list[float] = []
        self.seen_trade_ids: set[str] = set()
        self.halted = False

    # ── market data ────────────────────────────────────────────────────────

    async def on_frame(self, stream: str, data: dict) -> None:
        if stream.endswith("@depth5"):
            if data["bids"] and data["asks"]:
                self.mid = (Decimal(data["bids"][0][0]) + Decimal(data["asks"][0][0])) / 2

    def reference(self) -> Decimal | None:
        return self.mid

    # ── risk ───────────────────────────────────────────────────────────────

    def inventory(self) -> Decimal:
        free, locked = self.c.balances().get(self.base_asset, ("0", "0"))
        return Decimal(free) + Decimal(locked)

    def record_fills(self) -> int:
        """Count new fills since last check via myTrades (orderId lets you
        attribute them to quotes). Returns fills in the last hour."""
        now = time.time()
        for t in self.c.my_trades(SYMBOL, limit=50):
            if t["id"] not in self.seen_trade_ids:
                self.seen_trade_ids.add(t["id"])
                if t["time"] / 1000 > now - 3600:
                    self.fill_times.append(t["time"] / 1000)
        self.fill_times = [x for x in self.fill_times if x > now - 3600]
        return len(self.fill_times)

    def settlement_health(self) -> tuple[int, Decimal]:
        s = self.c.settlements_summary(SYMBOL)["total"]
        return int(s["counts"]["failed"]), Decimal(s["unsettledQuoteQty"])

    # ── quoting ────────────────────────────────────────────────────────────

    def ladder(self, ref: Decimal, skew: Decimal) -> list[tuple[str, Decimal, Decimal]]:
        """[(side, price, qty)] for LEVELS levels each side. ``skew`` shifts
        the whole ladder in bps (positive = we are long, quote lower)."""
        out = []
        for i in range(LEVELS):
            off = (SPREAD_BPS / 2 + STEP_BPS * i) / Decimal(10_000)
            bid = q(ref * (1 - off - skew / Decimal(10_000)), self.tick, ROUND_DOWN)
            ask = q(ref * (1 + off - skew / Decimal(10_000)), self.tick, ROUND_UP)
            for side, px in (("BUY", bid), ("SELL", ask)):
                qty = q(QUOTE_NOTIONAL / px, self.step, ROUND_UP)
                qty = max(qty, self.min_qty)
                if qty * px < self.min_notional:
                    qty = q(self.min_notional / px, self.step, ROUND_UP) + self.step
                out.append((side, px, qty))
        return out

    def requote(self) -> None:
        ref = self.reference()
        if ref is None:
            return
        fills_1h = self.record_fills()
        failed, unsettled = self.settlement_health()
        inv = self.inventory()
        print(f"ref={ref} inv={inv} fills/1h={fills_1h} failed={failed} unsettled={unsettled}"
              f" weight={self.c.used_weight_1m} orders/1m={self.c.order_count_1m}")

        if fills_1h >= MAX_FILLS_PER_HOUR:
            print("fill budget reached: each fill costs validator traffic; pulling quotes")
            self.c.cancel_all(SYMBOL)
            return
        if failed > 0:
            print("failed settlement rows present: pulling quotes until ops clears them")
            self.c.cancel_all(SYMBOL)
            return

        skew = Decimal(0)
        if MAX_INVENTORY_BASE > 0:
            skew = (inv / MAX_INVENTORY_BASE) * SPREAD_BPS  # long → shade both sides down
        levels = self.ladder(ref, skew)
        if inv >= MAX_INVENTORY_BASE:
            levels = [l for l in levels if l[0] == "SELL"]
        elif inv <= -MAX_INVENTORY_BASE:
            levels = [l for l in levels if l[0] == "BUY"]

        # Simple and safe: pull the ladder, then repost. One weight-1 call
        # (not order-counted) plus one order per level.
        self.c.cancel_all(SYMBOL)
        stamp = int(time.time())
        for i, (side, px, qty) in enumerate(levels):
            try:
                self.c.place_order(SYMBOL, side, str(qty), str(px), client_order_id=f"mm-{stamp}-{i}")
            except RockyError as e:
                print(f"  {side} {qty}@{px} rejected: {e.code} {e.msg}")
                if e.code in (-2010, -2012):  # frozen / not enrolled: stop
                    self.halt()
                    return

    def halt(self) -> None:
        self.halted = True
        try:
            print("kill switch: cancel-all", len(self.c.cancel_all(SYMBOL)), "orders cancelled")
        except Exception as exc:  # noqa: BLE001
            print("cancel-all failed:", exc)

    async def run(self) -> None:
        acct = self.c.account()
        seg = acct.get("settlement", {})
        print(f"account segment={seg.get('segment')} frozen={seg.get('frozen')} party={seg.get('party')}")
        if seg.get("frozen"):
            raise SystemExit("account frozen: contact Rocky operations")

        ws = StreamClient([stream_name(SYMBOL, "depth5")], base=WS_BASE)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.halt)
        feed = asyncio.create_task(ws.run(self.on_frame))
        try:
            while not self.halted:
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self.requote)
                except RockyError as e:
                    print("requote error:", e)
                    if e.rate_limited:
                        await asyncio.sleep(10)
                await asyncio.sleep(REQUOTE_S)
        finally:
            ws.stop()
            feed.cancel()
            if not self.halted:
                self.halt()


if __name__ == "__main__":
    asyncio.run(Quoter().run())
