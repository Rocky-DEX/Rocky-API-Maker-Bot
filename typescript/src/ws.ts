/**
 * Public WebSocket streams (`@depth5/10/20`, `@trade`, `@kline_1m`,
 * `@ticker`) over the combined endpoint, with reconnect. Uses the global
 * `WebSocket` (Node 22+). There is no subscribe protocol and no user-data
 * stream: order and fill state is REST-only.
 */
export const PRODUCTION_WS = "wss://api.rocky.exchange";

export type FrameHandler = (stream: string, data: unknown) => void;

export function streamName(symbol: string, suffix: string): string {
  return `${symbol.toLowerCase()}@${suffix}`;
}

export class StreamClient {
  readonly url: string;
  private stopped = false;
  private socket: WebSocket | null = null;

  constructor(streams: string[], base = PRODUCTION_WS, private readonly reconnectDelayMs = 2000) {
    this.url = `${base.replace(/\/$/, "")}/stream?streams=${streams.join("/")}`;
  }

  stop(): void {
    this.stopped = true;
    this.socket?.close();
  }

  /** Deliver `(stream, data)` per frame until `stop()`; reconnects on close/error. */
  run(handler: FrameHandler): void {
    if (this.stopped) return;
    const ws = new WebSocket(this.url);
    this.socket = ws;
    ws.onmessage = (ev) => {
      const msg = JSON.parse(String(ev.data)) as { stream: string; data: unknown };
      handler(msg.stream, msg.data);
    };
    ws.onerror = () => {
      /* onclose follows */
    };
    ws.onclose = () => {
      if (this.stopped) return;
      console.log(`[ws] closed; reconnecting in ${this.reconnectDelayMs}ms`);
      setTimeout(() => this.run(handler), this.reconnectDelayMs);
    };
  }
}
