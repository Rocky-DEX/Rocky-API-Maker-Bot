"""Run the Binance-fed multi-pair Spot quoter across CC-USDCX, CSOL-MOD,
ISOL-MOD, ASOL-MOD, and ASOL-TUSDT (configurable via MM_SYMBOLS).

Usage:
    export ROCKY_KEY_TYPE=ED25519
    export ROCKY_API_KEY=...
    export ROCKY_ED25519_SEED_FILE=./ed25519.seed
    export MM_SYMBOLS=CC-USDCX,CSOL-MOD,ISOL-MOD,ASOL-MOD,ASOL-TUSDT
    export MM_DRY_RUN=true   # inspect quotes first, then set false
    python examples/multi_pair_quoter.py
"""

from __future__ import annotations

import asyncio
import logging
import os
from decimal import Decimal

from _config import make_client
from rocky_spot.multi_quoter import DEFAULT_SYMBOLS, MultiPairQuoter, QuoterConfig


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def load_config_from_env() -> QuoterConfig:
    raw_syms = os.environ.get("MM_SYMBOLS", ",".join(DEFAULT_SYMBOLS))
    symbols = tuple(s.strip().upper() for s in raw_syms.split(",") if s.strip())
    return QuoterConfig(
        symbols=symbols,
        levels=int(os.environ.get("MM_LEVELS", "4")),
        spread_bps=Decimal(os.environ.get("MM_SPREAD_BPS", "20")),
        step_bps=Decimal(os.environ.get("MM_STEP_BPS", "15")),
        quote_notional_usd=Decimal(os.environ.get("MM_QUOTE_NOTIONAL", "50")),
        level_growth=Decimal(os.environ.get("MM_LEVEL_GROWTH", "1.35")),
        max_skew_bps=Decimal(os.environ.get("MM_MAX_SKEW_BPS", "25")),
        balance_utilization=Decimal(os.environ.get("MM_BALANCE_UTILIZATION", "0.90")),
        requote_interval_s=float(os.environ.get("MM_REQUOTE_S", "3")),
        requote_drift_bps=Decimal(os.environ.get("MM_REQUOTE_DRIFT_BPS", "5")),
        max_quote_age_s=float(os.environ.get("MM_MAX_QUOTE_AGE_S", "30")),
        feed_stale_ms=int(os.environ.get("MM_FEED_STALE_MS", "15000")),
        max_fills_per_hour=int(os.environ.get("MM_MAX_FILLS_PER_HOUR", "300")),
        mod_peg_adjust=_bool_env("MM_MOD_PEG_ADJUST", False),
        dry_run=_bool_env("MM_DRY_RUN", False),
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = load_config_from_env()
    client = make_client()
    quoter = MultiPairQuoter(client=client, cfg=cfg)
    asyncio.run(quoter.run())


if __name__ == "__main__":
    main()
