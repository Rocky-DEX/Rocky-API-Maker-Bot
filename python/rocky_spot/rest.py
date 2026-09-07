"""REST client for ``/api/v3``.

Every signed call puts its parameters in the **query string** (including
``POST /api/v3/order``), adds ``timestamp`` (server-clock corrected) and
``recvWindow``, and appends ``signature`` last. Rate-limit headers from the
last response are kept on :attr:`SpotClient.last_headers` so a strategy can
throttle itself before the gateway does.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

import requests

from .signing import Signer, canonical_query, signed_query

PRODUCTION = "https://api.rocky.exchange"


class RockyError(Exception):
    """A non-2xx response. ``code`` / ``msg`` follow the ``{code, msg}`` envelope."""

    def __init__(self, status: int, code: Optional[int], msg: str, body: Any) -> None:
        super().__init__(f"HTTP {status} code={code} {msg}")
        self.status = status
        self.code = code
        self.msg = msg
        self.body = body

    @property
    def unknown_order(self) -> bool:
        return self.code == -2011

    @property
    def rate_limited(self) -> bool:
        return self.status == 429


class SpotClient:
    def __init__(
        self,
        api_key: str,
        signer: Signer,
        base: str = PRODUCTION,
        recv_window_ms: int = 5000,
        timeout_s: float = 15.0,
    ) -> None:
        self.base = base.rstrip("/")
        self.signer = signer
        self.recv_window_ms = recv_window_ms
        self.timeout_s = timeout_s
        self.clock_offset_ms = 0
        self.last_headers: Mapping[str, str] = {}
        self._s = requests.Session()
        self._s.headers["X-MBX-APIKEY"] = api_key

    # ── transport ──────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, query: str) -> Any:
        url = f"{self.base}{path}" + (f"?{query}" if query else "")
        r = self._s.request(method, url, timeout=self.timeout_s)
        self.last_headers = r.headers
        try:
            body = r.json()
        except ValueError:
            body = r.text
        if r.status_code >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            msg = body.get("msg", body.get("error", r.text)) if isinstance(body, dict) else str(body)
            raise RockyError(r.status_code, code, msg, body)
        return body

    def public(self, path: str, params: Optional[Mapping[str, object]] = None) -> Any:
        return self._request("GET", path, canonical_query(params or {}))

    def signed(self, method: str, path: str, params: Optional[Mapping[str, object]] = None) -> Any:
        p = dict(params or {})
        p["recvWindow"] = self.recv_window_ms
        p["timestamp"] = int(time.time() * 1000) + self.clock_offset_ms
        return self._request(method, path, signed_query(p, self.signer))

    # ── public market data ─────────────────────────────────────────────────

    def ping(self) -> Any:
        return self.public("/api/v3/ping")

    def server_time(self) -> int:
        return int(self.public("/api/v3/time")["serverTime"])

    def sync_clock(self) -> int:
        """Measure server − local offset and apply it to future timestamps."""
        t0 = time.time() * 1000
        server = self.server_time()
        t1 = time.time() * 1000
        self.clock_offset_ms = int(server - (t0 + t1) / 2)
        return self.clock_offset_ms

    def exchange_info(self) -> Any:
        return self.public("/api/v3/exchangeInfo")

    def symbol_filters(self, symbol: str) -> dict:
        """``{"tickSize", "stepSize", "minQty", "minNotional"}`` as strings."""
        for s in self.exchange_info()["symbols"]:
            if s["symbol"] == symbol:
                out: dict = {}
                for f in s["filters"]:
                    out.update({k: v for k, v in f.items() if k != "filterType"})
                return out
        raise KeyError(symbol)

    def depth(self, symbol: str, limit: int = 20) -> Any:
        return self.public("/api/v3/depth", {"symbol": symbol, "limit": limit})

    def trades(self, symbol: str, limit: int = 100) -> Any:
        return self.public("/api/v3/trades", {"symbol": symbol, "limit": limit})

    def klines(self, symbol: str, interval: str = "1m", limit: int = 100) -> Any:
        return self.public("/api/v3/klines", {"symbol": symbol, "interval": interval, "limit": limit})

    def ticker_24hr(self, symbol: Optional[str] = None) -> Any:
        return self.public("/api/v3/ticker/24hr", {"symbol": symbol})

    # ── orders ─────────────────────────────────────────────────────────────

    def place_order(
        self,
        symbol: str,
        side: str,
        quantity: str,
        price: Optional[str] = None,
        order_type: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Any:
        """LIMIT when ``price`` is given, MARKET otherwise. ``client_order_id``
        makes retries idempotent for 15 minutes."""
        return self.signed(
            "POST",
            "/api/v3/order",
            {
                "symbol": symbol,
                "side": side,
                "type": order_type or ("LIMIT" if price else "MARKET"),
                "quantity": quantity,
                "price": price,
                "newClientOrderId": client_order_id,
            },
        )

    def cancel_order(self, symbol: str, order_id: str) -> Any:
        return self.signed("DELETE", "/api/v3/order", {"symbol": symbol, "orderId": order_id})

    def cancel_all(self, symbol: str) -> list:
        """Cancel every resting order on ``symbol`` (weight 1, not charged to
        the order buckets). The kill switch."""
        return self.signed("DELETE", "/api/v3/openOrders", {"symbol": symbol})

    def get_order(self, symbol: str, order_id: str) -> Any:
        return self.signed("GET", "/api/v3/order", {"symbol": symbol, "orderId": order_id})

    def open_orders(self, symbol: Optional[str] = None) -> list:
        return self.signed("GET", "/api/v3/openOrders", {"symbol": symbol})

    def all_orders(self, symbol: Optional[str] = None, limit: int = 500) -> list:
        return self.signed("GET", "/api/v3/allOrders", {"symbol": symbol, "limit": limit})

    def my_trades(self, symbol: Optional[str] = None, limit: int = 500, order_id: Optional[str] = None) -> list:
        return self.signed("GET", "/api/v3/myTrades", {"symbol": symbol, "limit": limit, "orderId": order_id})

    # ── account & settlement ───────────────────────────────────────────────

    def account(self) -> Any:
        return self.signed("GET", "/api/v3/account")

    def balances(self) -> dict:
        """``{asset: (free, locked)}`` as strings."""
        return {b["asset"]: (b["free"], b["locked"]) for b in self.account()["balances"]}

    def settlements(self, symbol: Optional[str] = None, status: Optional[str] = None, limit: int = 500) -> list:
        return self.signed("GET", "/api/v3/settlements", {"symbol": symbol, "status": status, "limit": limit})

    def settlements_summary(self, symbol: Optional[str] = None) -> Any:
        return self.signed("GET", "/api/v3/settlements/summary", {"symbol": symbol})

    # ── rate-limit telemetry ───────────────────────────────────────────────

    @property
    def used_weight_1m(self) -> Optional[int]:
        v = self.last_headers.get("x-mbx-used-weight-1m")
        return int(v) if v is not None else None

    @property
    def order_count_1m(self) -> Optional[int]:
        v = self.last_headers.get("x-mbx-order-count-1m")
        return int(v) if v is not None else None
