"""Multi-pair Binance-fed two-sided Spot quoter for Rocky Exchange.

Designed for external / wallet-funded market makers (`ext-mm-*`) or liquidity
accounts quoting multiple Rocky spot order books from a single process:
  - Default symbols: CC-USDCX, CSOL-MOD, ISOL-MOD, ASOL-MOD, ASOL-TUSDT
  - External Binance Futures bookTicker feed (CCUSDT / SOLUSDT) so empty books
    bootstrap cleanly without circular self-referencing.
  - Optional MOD/USD peg adjustment from Rocky's live MOD-USDM1 book.
  - Dynamic `/api/v3/exchangeInfo` filters (tickSize, stepSize, minQty, minNotional).
  - Hard wallet balance budgeting so quotes never exceed available free balances.
  - Drift-gated requoting, stale-feed cancel-all, settlement health & fill-budget
    guards, dry-run mode, and clean SIGINT/SIGTERM cancel-all kill switch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import Any, Mapping, Sequence

import requests
import websockets

from .rest import RockyError, SpotClient

log = logging.getLogger(__name__)

BINANCE_FAPI_WS = "wss://fstream.binance.com/stream"
BINANCE_FAPI_BOOK_TICKER_REST = "https://fapi.binance.com/fapi/v1/ticker/bookTicker"

DEFAULT_SYMBOLS: tuple[str, ...] = (
    "CC-USDCX",
    "CSOL-MOD",
    "ISOL-MOD",
    "ASOL-MOD",
    "ASOL-TUSDT",
)

# Rocky spot symbol -> Binance USDT-M futures feed symbol.
DEFAULT_FEED_MAP: dict[str, str] = {
    "CC-USDCX": "CCUSDT",
    "CSOL-MOD": "SOLUSDT",
    "ISOL-MOD": "SOLUSDT",
    "ASOL-MOD": "SOLUSDT",
    "ASOL-TUSDT": "SOLUSDT",
    "ISOL-USDCX": "SOLUSDT",
    "ISOL-USDM1": "SOLUSDT",
    "CSOL-USDM1": "SOLUSDT",
    "ASOL-USDCX": "SOLUSDT",
    "CBTC-USDCX": "BTCUSDT",
    "CBTC-USDCB": "BTCUSDT",
    "CBTC-USDM1": "BTCUSDT",
    "BETH-USDCX": "ETHUSDT",
    "BETH-USDM1": "ETHUSDT",
    "CHYPE-USDCX": "HYPEUSDT",
    "CHYPE-USDM1": "HYPEUSDT",
}

MOD_PEG_MIN = Decimal("0.95")
MOD_PEG_MAX = Decimal("1.05")


def quantize_step(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    if step <= 0:
        raise ValueError(f"step must be positive, got {step}")
    return (value / step).quantize(Decimal(1), rounding=rounding) * step


def parse_binance_book_ticker(payload: Mapping[str, Any]) -> tuple[str, Decimal, int] | None:
    """Parse either a combined-stream WS payload or raw bookTicker dict.
    Returns ``(binance_symbol, mid_price, ts_ms)`` or ``None``."""
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    if not isinstance(data, Mapping):
        return None
    bsym = str(data.get("s") or data.get("symbol") or "").upper()
    bid_raw = data.get("b") or data.get("bidPrice")
    ask_raw = data.get("a") or data.get("askPrice")
    if not bsym or bid_raw is None or ask_raw is None:
        return None
    try:
        bid = Decimal(str(bid_raw))
        ask = Decimal(str(ask_raw))
    except Exception:  # noqa: BLE001
        return None
    if bid <= 0 or ask <= 0 or bid > ask:
        return None
    ts_raw = data.get("E") or data.get("T") or data.get("time") or int(time.time() * 1000)
    return bsym, (bid + ask) / Decimal(2), int(ts_raw)


def clamp_mod_peg(raw_mid: Decimal | None) -> Decimal:
    """Clamp MOD/USD reference price inside a safe stablecoin corridor."""
    if raw_mid is None or raw_mid < MOD_PEG_MIN or raw_mid > MOD_PEG_MAX:
        return Decimal("1")
    return raw_mid


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    base_asset: str
    quote_asset: str
    tick_size: Decimal
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal
    binance_symbol: str


@dataclass(frozen=True)
class QuoteLevel:
    side: str  # "BUY" | "SELL"
    price: Decimal
    qty: Decimal


@dataclass(frozen=True)
class QuoterConfig:
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS
    levels: int = 4
    spread_bps: Decimal = Decimal("20")       # total spread across best bid/ask
    step_bps: Decimal = Decimal("15")         # spacing between consecutive levels
    quote_notional_usd: Decimal = Decimal("50")  # target quote value per level
    level_growth: Decimal = Decimal("1.35")   # outer levels gradually thicker
    max_skew_bps: Decimal = Decimal("25")     # max inventory skew shift
    balance_utilization: Decimal = Decimal("0.90")  # leave 10% buffer for fees/rounding
    requote_interval_s: float = 3.0
    requote_drift_bps: Decimal = Decimal("5")
    max_quote_age_s: float = 30.0
    feed_stale_ms: int = 15_000
    max_fills_per_hour: int = 300
    mod_peg_adjust: bool = False
    dry_run: bool = False


def compute_inventory_skew_bps(
    base_total: Decimal,
    quote_total: Decimal,
    ref_price: Decimal,
    max_skew_bps: Decimal,
) -> Decimal:
    """Return positive bps when overweight base (shift quotes lower to sell),
    negative bps when underweight base (shift quotes higher to buy)."""
    if ref_price <= 0 or max_skew_bps <= 0:
        return Decimal("0")
    base_val = max(base_total, Decimal("0")) * ref_price
    quote_val = max(quote_total, Decimal("0"))
    total_val = base_val + quote_val
    if total_val <= 0:
        return Decimal("0")
    imbalance = (base_val / total_val) - Decimal("0.5")  # [-0.5, +0.5]
    return (imbalance * Decimal("2")) * max_skew_bps


def build_balanced_ladder(
    spec: SymbolSpec,
    ref_price: Decimal,
    base_free: Decimal,
    quote_free: Decimal,
    cfg: QuoterConfig,
    skew_bps: Decimal = Decimal("0"),
) -> list[QuoteLevel]:
    """Compute a valid, balance-bounded two-sided quote ladder."""
    if ref_price <= 0 or cfg.levels <= 0:
        return []

    bps_denom = Decimal("10000")
    min_notional_safe = spec.min_notional * Decimal("1.02")
    rem_quote = max(quote_free, Decimal("0")) * cfg.balance_utilization
    rem_base = max(base_free, Decimal("0")) * cfg.balance_utilization

    bids: list[QuoteLevel] = []
    asks: list[QuoteLevel] = []
    seen_bids: set[Decimal] = set()
    seen_asks: set[Decimal] = set()

    for idx in range(cfg.levels):
        half_off = (cfg.spread_bps / Decimal("2") + cfg.step_bps * idx) / bps_denom
        skew_shift = skew_bps / bps_denom
        target_notional = cfg.quote_notional_usd * (cfg.level_growth ** idx)

        bid_px = quantize_step(ref_price * (Decimal("1") - half_off - skew_shift), spec.tick_size, ROUND_DOWN)
        ask_px = quantize_step(ref_price * (Decimal("1") + half_off - skew_shift), spec.tick_size, ROUND_UP)

        # Ensure bid never crosses ask after tick rounding.
        if bid_px >= ask_px:
            bid_px = quantize_step(ref_price, spec.tick_size, ROUND_DOWN)
            ask_px = bid_px + spec.tick_size

        if bid_px > 0 and bid_px not in seen_bids:
            budget_notional = min(target_notional, rem_quote)
            qty = quantize_step(budget_notional / bid_px, spec.step_size, ROUND_DOWN)
            if qty >= spec.min_qty and qty * bid_px >= min_notional_safe:
                bids.append(QuoteLevel("BUY", bid_px, qty))
                seen_bids.add(bid_px)
                rem_quote -= qty * bid_px

        if ask_px > 0 and ask_px not in seen_asks:
            desired_qty = target_notional / ask_px
            qty = quantize_step(min(desired_qty, rem_base), spec.step_size, ROUND_DOWN)
            if qty >= spec.min_qty and qty * ask_px >= min_notional_safe:
                asks.append(QuoteLevel("SELL", ask_px, qty))
                seen_asks.add(ask_px)
                rem_base -= qty

    # Guard against accidental cross across levels.
    if bids and asks and bids[0].price >= asks[0].price:
        return []
    return bids + asks


class BinancePriceFeed:
    """Subscribes to Binance USDT-M Futures bookTicker streams for all needed legs."""

    def __init__(self, binance_symbols: Sequence[str], stale_after_ms: int = 15_000) -> None:
        self._symbols = sorted({s.upper() for s in binance_symbols})
        self._stale_ms = stale_after_ms
        self._prices: dict[str, tuple[Decimal, int]] = {}
        self._closed = False

    def seed_via_rest(self, timeout_s: float = 8.0) -> None:
        """Fetch an initial snapshot via REST so quotes don't wait for quiet streams."""
        for sym in self._symbols:
            try:
                resp = requests.get(
                    BINANCE_FAPI_BOOK_TICKER_REST,
                    params={"symbol": sym},
                    timeout=timeout_s,
                )
                resp.raise_for_status()
                parsed = parse_binance_book_ticker(resp.json())
                if parsed is not None:
                    bsym, mid, _ = parsed
                    self._prices[bsym] = (mid, int(time.time() * 1000))
            except Exception as exc:  # noqa: BLE001
                log.warning("binance REST seed failed for %s: %s", sym, exc)

    def update(self, payload: Mapping[str, Any]) -> None:
        parsed = parse_binance_book_ticker(payload)
        if parsed is None:
            return
        bsym, mid, _ = parsed
        self._prices[bsym] = (mid, int(time.time() * 1000))

    def mid(self, binance_symbol: str, now_ms: int | None = None) -> Decimal | None:
        entry = self._prices.get(binance_symbol.upper())
        if entry is None:
            return None
        price, ts_ms = entry
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if now - ts_ms > self._stale_ms:
            return None
        return price

    async def run(self) -> None:
        if not self._symbols:
            return
        streams = "/".join(f"{s.lower()}@bookTicker" for s in self._symbols)
        url = f"{BINANCE_FAPI_WS}?streams={streams}"
        backoff = 1.0
        while not self._closed:
            try:
                log.info("connecting binance feed: %s", url)
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    backoff = 1.0
                    async for raw in ws:
                        if self._closed:
                            break
                        self.update(json.loads(raw))
            except Exception as exc:  # noqa: BLE001
                if self._closed:
                    break
                log.warning("binance feed disconnected (%s), reconnecting in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def close(self) -> None:
        self._closed = True


@dataclass
class _SymbolState:
    last_ref: Decimal | None = None
    last_requote_s: float = 0.0
    seen_trade_ids: set[str] = field(default_factory=set)
    fill_times: list[float] = field(default_factory=list)


class MultiPairQuoter:
    def __init__(
        self,
        client: SpotClient,
        cfg: QuoterConfig,
        feed_map: Mapping[str, str] = DEFAULT_FEED_MAP,
    ) -> None:
        self.client = client
        self.cfg = cfg
        self.feed_map = {k.upper(): v.upper() for k, v in feed_map.items()}
        self.specs: dict[str, SymbolSpec] = {}
        self.states: dict[str, _SymbolState] = {}
        self.feed: BinancePriceFeed | None = None
        self.halted = False
        self._mod_usd: Decimal = Decimal("1")
        self._last_mod_fetch_s: float = 0.0

    def load_specs(self) -> None:
        info = self.client.exchange_info()
        by_symbol = {s["symbol"].upper(): s for s in info.get("symbols", [])}
        missing: list[str] = []
        for raw_sym in self.cfg.symbols:
            sym = raw_sym.strip().upper()
            if sym not in by_symbol:
                missing.append(sym)
                continue
            entry = by_symbol[sym]
            filters: dict[str, str] = {}
            for flt in entry.get("filters", []):
                filters.update({k: str(v) for k, v in flt.items() if k != "filterType"})
            bsym = self.feed_map.get(sym)
            if not bsym:
                raise ValueError(f"no Binance feed mapping configured for {sym}")
            self.specs[sym] = SymbolSpec(
                symbol=sym,
                base_asset=entry["baseAsset"],
                quote_asset=entry["quoteAsset"],
                tick_size=Decimal(filters["tickSize"]),
                step_size=Decimal(filters["stepSize"]),
                min_qty=Decimal(filters["minQty"]),
                min_notional=Decimal(filters["minNotional"]),
                binance_symbol=bsym,
            )
            self.states[sym] = _SymbolState()
        if missing:
            raise RuntimeError(
                f"symbols not active in /api/v3/exchangeInfo yet: {', '.join(missing)}"
            )
        self.feed = BinancePriceFeed(
            [spec.binance_symbol for spec in self.specs.values()],
            stale_after_ms=self.cfg.feed_stale_ms,
        )

    def _refresh_mod_peg(self) -> Decimal:
        if not self.cfg.mod_peg_adjust:
            return Decimal("1")
        now = time.time()
        if now - self._last_mod_fetch_s < 15.0:
            return self._mod_usd
        self._last_mod_fetch_s = now
        try:
            book = self.client.depth("MOD-USDM1", limit=1)
            if book.get("bids") and book.get("asks"):
                raw_mid = (Decimal(book["bids"][0][0]) + Decimal(book["asks"][0][0])) / Decimal("2")
                self._mod_usd = clamp_mod_peg(raw_mid)
        except Exception as exc:  # noqa: BLE001
            log.warning("MOD-USDM1 peg fetch failed, keeping %s: %s", self._mod_usd, exc)
        return self._mod_usd

    def reference_price(self, spec: SymbolSpec) -> Decimal | None:
        if self.feed is None:
            return None
        usd_mid = self.feed.mid(spec.binance_symbol)
        if usd_mid is None:
            return None
        if spec.quote_asset.upper() == "MOD" and self.cfg.mod_peg_adjust:
            return usd_mid / self._refresh_mod_peg()
        return usd_mid

    def _record_fills_1h(self, sym: str) -> int:
        state = self.states[sym]
        now = time.time()
        for t in self.client.my_trades(sym, limit=50):
            tid = str(t["id"])
            if tid not in state.seen_trade_ids:
                state.seen_trade_ids.add(tid)
                if t["time"] / 1000.0 > now - 3600.0:
                    state.fill_times.append(t["time"] / 1000.0)
        state.fill_times = [ts for ts in state.fill_times if ts > now - 3600.0]
        return len(state.fill_times)

    def _should_requote(self, sym: str, ref: Decimal) -> bool:
        st = self.states[sym]
        if st.last_ref is None:
            return True
        if time.time() - st.last_requote_s >= self.cfg.max_quote_age_s:
            return True
        drift_bps = abs(ref - st.last_ref) / st.last_ref * Decimal("10000")
        return drift_bps >= self.cfg.requote_drift_bps

    def _cancel_symbol(self, sym: str) -> None:
        if self.cfg.dry_run:
            log.info("[dry-run] cancel_all(%s)", sym)
            return
        try:
            self.client.cancel_all(sym)
        except Exception as exc:  # noqa: BLE001
            log.warning("cancel_all(%s) failed: %s", sym, exc)

    def cancel_all_symbols(self) -> None:
        for sym in self.specs:
            self._cancel_symbol(sym)

    def requote_once(self) -> None:
        if self.halted:
            return
        raw_balances = self.client.balances()
        # Normalize keys case-insensitively while preserving free + locked totals.
        bal_free: dict[str, Decimal] = {}
        bal_total: dict[str, Decimal] = {}
        for asset, (free_s, locked_s) in raw_balances.items():
            k = asset.upper()
            free_d, locked_d = Decimal(free_s), Decimal(locked_s)
            bal_free[k] = free_d
            bal_total[k] = free_d + locked_d

        for sym, spec in self.specs.items():
            ref = self.reference_price(spec)
            if ref is None:
                log.warning("%s: stale/missing %s feed -> pulling quotes", sym, spec.binance_symbol)
                self._cancel_symbol(sym)
                self.states[sym].last_ref = None
                continue

            if not self._should_requote(sym, ref):
                continue

            if not self.cfg.dry_run:
                fills_1h = self._record_fills_1h(sym)
                if fills_1h >= self.cfg.max_fills_per_hour:
                    log.warning("%s: hourly fill budget (%d) reached -> pulling quotes", sym, fills_1h)
                    self._cancel_symbol(sym)
                    continue
                try:
                    summary = self.client.settlements_summary(sym)["total"]
                    if int(summary["counts"]["failed"]) > 0:
                        log.error("%s: failed settlements detected -> pulling quotes", sym)
                        self._cancel_symbol(sym)
                        continue
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s: settlements_summary check failed: %s", sym, exc)

            # Pull existing resting orders before computing spendable balance.
            self._cancel_symbol(sym)
            if not self.cfg.dry_run:
                # Re-read balances after cancel so unlocked funds are quotable immediately.
                refreshed = self.client.balances()
                for asset in (spec.base_asset, spec.quote_asset):
                    for k, (f_s, l_s) in refreshed.items():
                        if k.upper() == asset.upper():
                            bal_free[asset.upper()] = Decimal(f_s)
                            bal_total[asset.upper()] = Decimal(f_s) + Decimal(l_s)

            base_key = spec.base_asset.upper()
            quote_key = spec.quote_asset.upper()
            base_free = bal_free.get(base_key, Decimal("0"))
            quote_free = bal_free.get(quote_key, Decimal("0"))
            skew = compute_inventory_skew_bps(
                bal_total.get(base_key, Decimal("0")),
                bal_total.get(quote_key, Decimal("0")),
                ref,
                self.cfg.max_skew_bps,
            )
            ladder = build_balanced_ladder(spec, ref, base_free, quote_free, self.cfg, skew)
            log.info(
                "%s ref=%s skew=%sbps base_free=%s quote_free=%s levels=%d",
                sym, ref.normalize(), skew.quantize(Decimal("0.1")), base_free, quote_free, len(ladder),
            )

            stamp = int(time.time() * 1000)
            for idx, lvl in enumerate(ladder):
                if self.cfg.dry_run:
                    log.info("[dry-run] %s %s %s @ %s", sym, lvl.side, lvl.qty, lvl.price)
                    continue
                try:
                    self.client.place_order(
                        sym,
                        lvl.side,
                        format(lvl.qty, "f"),
                        format(lvl.price, "f"),
                        client_order_id=f"mq-{sym.lower()}-{stamp}-{idx}",
                    )
                except RockyError as exc:
                    log.warning("%s %s %s@%s rejected: code=%s %s", sym, lvl.side, lvl.qty, lvl.price, exc.code, exc.msg)
                    if exc.code in (-2010, -2012):
                        log.error("account frozen or not enrolled (code=%s); halting quoter", exc.code)
                        self.halted = True
                        self.cancel_all_symbols()
                        return

            self.states[sym].last_ref = ref
            self.states[sym].last_requote_s = time.time()

    async def run(self) -> None:
        acct = self.client.account()
        seg = acct.get("settlement", {})
        log.info(
            "connected account segment=%s frozen=%s party=%s dry_run=%s",
            seg.get("segment"), seg.get("frozen"), seg.get("party"), self.cfg.dry_run,
        )
        if seg.get("frozen"):
            raise SystemExit("account is frozen: contact Rocky operations before quoting")

        self.load_specs()
        assert self.feed is not None
        self.feed.seed_via_rest()

        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()

        def _on_signal() -> None:
            log.info("shutdown signal received; cancelling all quotes")
            self.halted = True
            stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _on_signal)

        feed_task = asyncio.create_task(self.feed.run(), name="binance_feed")
        try:
            while not stop_event.is_set() and not self.halted:
                try:
                    await asyncio.to_thread(self.requote_once)
                except Exception as exc:  # noqa: BLE001
                    log.exception("requote cycle failed: %s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self.cfg.requote_interval_s)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.feed.close()
            feed_task.cancel()
            await asyncio.gather(feed_task, return_exceptions=True)
            self.cancel_all_symbols()
