from decimal import Decimal

from rocky_spot.multi_quoter import (
    DEFAULT_FEED_MAP,
    DEFAULT_SYMBOLS,
    QuoterConfig,
    SymbolSpec,
    build_balanced_ladder,
    clamp_mod_peg,
    compute_inventory_skew_bps,
    parse_binance_book_ticker,
)


def _spec(symbol: str, base: str, quote: str, tick: str = "0.01", step: str = "0.01") -> SymbolSpec:
    return SymbolSpec(
        symbol=symbol,
        base_asset=base,
        quote_asset=quote,
        tick_size=Decimal(tick),
        step_size=Decimal(step),
        min_qty=Decimal(step),
        min_notional=Decimal("1.5"),
        binance_symbol=DEFAULT_FEED_MAP[symbol],
    )


def test_default_symbols_and_feed_mapping():
    assert DEFAULT_SYMBOLS == (
        "CC-USDCX",
        "CSOL-MOD",
        "ISOL-MOD",
        "ASOL-MOD",
        "ASOL-TUSDT",
    )
    assert DEFAULT_FEED_MAP["CC-USDCX"] == "CCUSDT"
    for sym in ("CSOL-MOD", "ISOL-MOD", "ASOL-MOD", "ASOL-TUSDT"):
        assert DEFAULT_FEED_MAP[sym] == "SOLUSDT"


def test_parse_binance_book_ticker_ws_and_rest():
    ws_msg = {"stream": "solusdt@bookTicker", "data": {"s": "SOLUSDT", "b": "57.80", "a": "57.90", "E": 123456}}
    assert parse_binance_book_ticker(ws_msg) == ("SOLUSDT", Decimal("57.85"), 123456)

    rest_msg = {"symbol": "CCUSDT", "bidPrice": "0.06910", "askPrice": "0.06930", "time": 999}
    assert parse_binance_book_ticker(rest_msg) == ("CCUSDT", Decimal("0.06920"), 999)

    # Crossed or malformed payloads must be rejected.
    assert parse_binance_book_ticker({"s": "SOLUSDT", "b": "60", "a": "59"}) is None


def test_clamp_mod_peg():
    assert clamp_mod_peg(Decimal("0.996")) == Decimal("0.996")
    assert clamp_mod_peg(Decimal("0.50")) == Decimal("1")
    assert clamp_mod_peg(Decimal("1.20")) == Decimal("1")
    assert clamp_mod_peg(None) == Decimal("1")


def test_build_balanced_ladder_respects_filters_and_balances():
    spec = _spec("CSOL-MOD", "cSOL", "MOD", tick="0.01", step="0.01")
    cfg = QuoterConfig(
        levels=3,
        spread_bps=Decimal("20"),
        step_bps=Decimal("15"),
        quote_notional_usd=Decimal("50"),
        level_growth=Decimal("1.2"),
        balance_utilization=Decimal("0.90"),
    )
    levels = build_balanced_ladder(
        spec,
        ref_price=Decimal("58.00"),
        base_free=Decimal("10"),
        quote_free=Decimal("500"),
        cfg=cfg,
    )
    bids = [l for l in levels if l.side == "BUY"]
    asks = [l for l in levels if l.side == "SELL"]
    assert len(bids) == 3
    assert len(asks) == 3
    assert bids[0].price < Decimal("58.00") < asks[0].price
    assert bids[0].price > bids[1].price > bids[2].price
    assert asks[0].price < asks[1].price < asks[2].price
    assert sum(l.qty * l.price for l in bids) <= Decimal("500") * Decimal("0.90")
    assert sum(l.qty for l in asks) <= Decimal("10") * Decimal("0.90")
    for lvl in levels:
        assert lvl.qty >= spec.min_qty
        assert lvl.qty * lvl.price >= spec.min_notional


def test_cc_usdcx_fine_tick_stays_uncrossed():
    spec = _spec("CC-USDCX", "CC", "USDCx", tick="0.00001", step="1")
    cfg = QuoterConfig(levels=3, spread_bps=Decimal("20"), step_bps=Decimal("10"), quote_notional_usd=Decimal("30"))
    levels = build_balanced_ladder(
        spec,
        ref_price=Decimal("0.06920"),
        base_free=Decimal("5000"),
        quote_free=Decimal("300"),
        cfg=cfg,
    )
    bids = [l for l in levels if l.side == "BUY"]
    asks = [l for l in levels if l.side == "SELL"]
    assert len(bids) == 3 and len(asks) == 3
    assert bids[0].price < asks[0].price


def test_one_sided_when_inventory_empty_on_one_side():
    spec = _spec("ASOL-TUSDT", "aSOL", "TUSDT")
    cfg = QuoterConfig(levels=3, quote_notional_usd=Decimal("50"))
    levels = build_balanced_ladder(
        spec,
        ref_price=Decimal("58.00"),
        base_free=Decimal("0"),
        quote_free=Decimal("200"),
        cfg=cfg,
    )
    assert all(l.side == "BUY" for l in levels)
    assert len(levels) == 3


def test_inventory_skew_direction():
    # Overweight base -> positive skew (shade quotes down to sell base)
    assert compute_inventory_skew_bps(Decimal("10"), Decimal("0"), Decimal("58"), Decimal("25")) == Decimal("25")
    # Overweight quote -> negative skew (shade quotes up to buy base)
    assert compute_inventory_skew_bps(Decimal("0"), Decimal("580"), Decimal("58"), Decimal("25")) == Decimal("-25")
    # Balanced 50/50 -> zero skew
    assert compute_inventory_skew_bps(Decimal("10"), Decimal("580"), Decimal("58"), Decimal("25")) == Decimal("0")
