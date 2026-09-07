/**
 * REST client for `/api/v3`. Every signed call puts its parameters in the
 * query string (including `POST /api/v3/order`), adds a server-clock
 * corrected `timestamp` and `recvWindow`, and appends `signature` last.
 */
import { canonicalQuery, signedQuery, type Params, type Signer } from "./signing.js";

export const PRODUCTION = "https://api.rocky.exchange";

export class RockyError extends Error {
  constructor(
    readonly status: number,
    readonly code: number | null,
    readonly msg: string,
    readonly body: unknown,
  ) {
    super(`HTTP ${status} code=${code} ${msg}`);
  }
  get unknownOrder(): boolean {
    return this.code === -2011;
  }
  get rateLimited(): boolean {
    return this.status === 429;
  }
}

export interface Balance {
  asset: string;
  free: string;
  locked: string;
}
export interface Account {
  canTrade: boolean;
  balances: Balance[];
  settlement?: { segment: "wallet" | "internal"; enrolled: boolean; frozen: boolean; party: string | null };
}
export interface OrderAck {
  symbol: string;
  orderId: string;
  clientOrderId: string;
  status: string;
  price: string;
  origQty: string;
  executedQty: string;
  side: string;
  type: string;
}
export interface Trade {
  id: string;
  orderId: string | null;
  symbol: string;
  price: string;
  qty: string;
  quoteQty: string;
  time: number;
  isBuyer: boolean;
  isMaker: boolean;
  settlementStatus: string;
  cantonUpdateId: string | null;
}
export interface Settlement {
  tradeId: string;
  orderId: string | null;
  symbol: string;
  side: string;
  price: string;
  qty: string;
  quoteQty: string;
  settlementStatus: string;
  attempts: number;
  cantonUpdateId: string | null;
  lastError: string | null;
  nextAttemptTime: number | null;
  updateTime: number;
}
export interface SettlementCounts {
  counts: Record<string, number>;
  unsettledQuoteQty: string;
  symbol?: string;
}
export interface SettlementSummary {
  bySymbol: SettlementCounts[];
  total: SettlementCounts;
}
export interface SymbolFilters {
  tickSize: string;
  stepSize: string;
  minQty: string;
  minNotional: string;
}

export interface SpotClientOptions {
  base?: string;
  recvWindowMs?: number;
  timeoutMs?: number;
}

export class SpotClient {
  readonly base: string;
  clockOffsetMs = 0;
  lastHeaders: Headers = new Headers();
  private readonly recvWindowMs: number;
  private readonly timeoutMs: number;

  constructor(
    private readonly apiKey: string,
    private readonly signer: Signer,
    opts: SpotClientOptions = {},
  ) {
    this.base = (opts.base ?? PRODUCTION).replace(/\/$/, "");
    this.recvWindowMs = opts.recvWindowMs ?? 5000;
    this.timeoutMs = opts.timeoutMs ?? 15000;
  }

  // ── transport ─────────────────────────────────────────────────────────

  private async request<T>(method: string, path: string, query: string): Promise<T> {
    const url = `${this.base}${path}${query ? `?${query}` : ""}`;
    const r = await fetch(url, {
      method,
      headers: { "X-MBX-APIKEY": this.apiKey },
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    this.lastHeaders = r.headers;
    const text = await r.text();
    let body: unknown = text;
    try {
      body = JSON.parse(text);
    } catch {
      /* non-JSON body */
    }
    if (r.status >= 400) {
      const b = (typeof body === "object" && body) as { code?: number; msg?: string; error?: string } | null;
      throw new RockyError(r.status, b?.code ?? null, b?.msg ?? b?.error ?? text, body);
    }
    return body as T;
  }

  public<T = unknown>(path: string, params: Params = {}): Promise<T> {
    return this.request<T>("GET", path, canonicalQuery(params));
  }

  signed<T = unknown>(method: string, path: string, params: Params = {}): Promise<T> {
    const p: Params = { ...params, recvWindow: this.recvWindowMs, timestamp: Date.now() + this.clockOffsetMs };
    return this.request<T>(method, path, signedQuery(p, this.signer));
  }

  // ── public market data ────────────────────────────────────────────────

  ping() {
    return this.public("/api/v3/ping");
  }
  async serverTime(): Promise<number> {
    return (await this.public<{ serverTime: number }>("/api/v3/time")).serverTime;
  }
  /** Measure server − local offset and apply it to future timestamps. */
  async syncClock(): Promise<number> {
    const t0 = Date.now();
    const server = await this.serverTime();
    const t1 = Date.now();
    this.clockOffsetMs = Math.round(server - (t0 + t1) / 2);
    return this.clockOffsetMs;
  }
  exchangeInfo() {
    return this.public<{ symbols: Array<{ symbol: string; baseAsset: string; quoteAsset: string; filters: Array<Record<string, string>> }> }>(
      "/api/v3/exchangeInfo",
    );
  }
  async symbolFilters(symbol: string): Promise<SymbolFilters & { baseAsset: string; quoteAsset: string }> {
    const info = await this.exchangeInfo();
    const s = info.symbols.find((x) => x.symbol === symbol);
    if (!s) throw new Error(`unknown symbol ${symbol}`);
    const out: Record<string, string> = { baseAsset: s.baseAsset, quoteAsset: s.quoteAsset };
    for (const f of s.filters) for (const [k, v] of Object.entries(f)) if (k !== "filterType") out[k] = v;
    return out as unknown as SymbolFilters & { baseAsset: string; quoteAsset: string };
  }
  depth(symbol: string, limit = 20) {
    return this.public<{ bids: [string, string][]; asks: [string, string][] }>("/api/v3/depth", { symbol, limit });
  }
  trades(symbol: string, limit = 100) {
    return this.public("/api/v3/trades", { symbol, limit });
  }
  klines(symbol: string, interval = "1m", limit = 100) {
    return this.public("/api/v3/klines", { symbol, interval, limit });
  }
  ticker24hr(symbol?: string) {
    return this.public("/api/v3/ticker/24hr", { symbol });
  }

  // ── orders ────────────────────────────────────────────────────────────

  /** LIMIT when `price` is given, MARKET otherwise. `clientOrderId` makes retries idempotent for 15 min. */
  placeOrder(o: { symbol: string; side: "BUY" | "SELL"; quantity: string; price?: string; clientOrderId?: string }) {
    return this.signed<OrderAck>("POST", "/api/v3/order", {
      symbol: o.symbol,
      side: o.side,
      type: o.price ? "LIMIT" : "MARKET",
      quantity: o.quantity,
      price: o.price,
      newClientOrderId: o.clientOrderId,
    });
  }
  cancelOrder(symbol: string, orderId: string) {
    return this.signed<{ orderId: string; status: string }>("DELETE", "/api/v3/order", { symbol, orderId });
  }
  /** Cancel every resting order on `symbol` — weight 1, never order-counted. The kill switch. */
  cancelAll(symbol: string) {
    return this.signed<Array<{ orderId: string; status: string }>>("DELETE", "/api/v3/openOrders", { symbol });
  }
  getOrder(symbol: string, orderId: string) {
    return this.signed<OrderAck & { status: string }>("GET", "/api/v3/order", { symbol, orderId });
  }
  openOrders(symbol?: string) {
    return this.signed<OrderAck[]>("GET", "/api/v3/openOrders", { symbol });
  }
  allOrders(symbol?: string, limit = 500) {
    return this.signed<OrderAck[]>("GET", "/api/v3/allOrders", { symbol, limit });
  }
  myTrades(symbol?: string, limit = 500, orderId?: string) {
    return this.signed<Trade[]>("GET", "/api/v3/myTrades", { symbol, limit, orderId });
  }

  // ── account & settlement ──────────────────────────────────────────────

  account() {
    return this.signed<Account>("GET", "/api/v3/account");
  }
  async balances(): Promise<Record<string, { free: string; locked: string }>> {
    const a = await this.account();
    return Object.fromEntries(a.balances.map((b) => [b.asset, { free: b.free, locked: b.locked }]));
  }
  settlements(symbol?: string, status?: string, limit = 500) {
    return this.signed<Settlement[]>("GET", "/api/v3/settlements", { symbol, status, limit });
  }
  settlementsSummary(symbol?: string) {
    return this.signed<SettlementSummary>("GET", "/api/v3/settlements/summary", { symbol });
  }

  // ── rate-limit telemetry ──────────────────────────────────────────────

  get usedWeight1m(): number | null {
    const v = this.lastHeaders.get("x-mbx-used-weight-1m");
    return v === null ? null : Number(v);
  }
  get orderCount1m(): number | null {
    const v = this.lastHeaders.get("x-mbx-order-count-1m");
    return v === null ? null : Number(v);
  }
}
