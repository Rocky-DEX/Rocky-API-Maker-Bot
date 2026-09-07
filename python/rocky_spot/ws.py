"""Public WebSocket streams (``@depth5/10/20``, ``@trade``, ``@kline_1m``,
``@ticker``) over the combined endpoint, with reconnect.

Stream names are lower-case symbol plus suffix: ``cbtc-usdcb@depth5``.
There is no subscribe protocol and no user-data stream: order and fill state
is REST-only (``openOrders`` / ``myTrades`` / ``settlements``).
"""

from __future__ import annotations

import asyncio
import json
from typing import Awaitable, Callable, Iterable

PRODUCTION_WS = "wss://api.rocky.exchange"

Handler = Callable[[str, dict], Awaitable[None]]


def stream_name(symbol: str, suffix: str) -> str:
    return f"{symbol.lower()}@{suffix}"


class StreamClient:
    def __init__(self, streams: Iterable[str], base: str = PRODUCTION_WS, reconnect_delay_s: float = 2.0) -> None:
        self.url = f"{base.rstrip('/')}/stream?streams=" + "/".join(streams)
        self.reconnect_delay_s = reconnect_delay_s
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self, handler: Handler) -> None:
        """Call ``handler(stream, data)`` per frame until :meth:`stop`.
        Reconnects on any transport error; the gateway pings every 20 s and
        drops a socket that stays silent for 60 s, so keepalive is automatic."""
        import websockets  # lazy: REST-only users need no websockets

        while not self._stop.is_set():
            try:
                async with websockets.connect(self.url, ping_interval=None) as ws:
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        msg = json.loads(raw)
                        await handler(msg["stream"], msg["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on anything
                if self._stop.is_set():
                    return
                print(f"[ws] {type(exc).__name__}: {exc}; reconnecting in {self.reconnect_delay_s}s")
                await asyncio.sleep(self.reconnect_delay_s)
