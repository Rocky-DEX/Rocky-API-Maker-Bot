/** A small two-sided quoter with the safety rails an external market maker
 * needs on Rocky: filters respected, cancel-all kill switch, inventory skew,
 * and a fill budget — every fill is a Canton transaction your validator
 * pays traffic for.   npm run mm
 *
 * The reference price is the exchange book mid from the depth5 stream.
 * Replace `reference()` with your own feed; the structure stays the same. */
import { RockyError, StreamClient, streamName } from "../src/index.js";
import { SYMBOL, WS_BASE, makeClient } from "./_config.js";

const LEVELS = Number(process.env.MM_LEVELS ?? 3);
const SPREAD_BPS = Number(process.env.MM_SPREAD_BPS ?? 20);
const STEP_BPS = Number(process.env.MM_STEP_BPS ?? 10);
const QUOTE_NOTIONAL = Number(process.env.MM_QUOTE_NOTIONAL ?? 50);
const REQUOTE_MS = Number(process.env.MM_REQUOTE_S ?? 5) * 1000;
const MAX_FILLS_PER_HOUR = Number(process.env.MM_MAX_FILLS_PER_HOUR ?? 120);
const MAX_INVENTORY_BASE = Number(process.env.MM_MAX_INVENTORY_BASE ?? 0.05);

const c = await makeClient();
const f = await c.symbolFilters(SYMBOL);
const tick = Number(f.tickSize), step = Number(f.stepSize), minQty = Number(f.minQty), minNotional = Number(f.minNotional);
const pxDp = dp(f.tickSize), qtyDp = dp(f.stepSize);

let mid: number | null = null;
let halted = false;
const seen = new Set<string>();
let fillTimes: number[] = [];

const acct = await c.account();
console.log(`account segment=${acct.settlement?.segment} frozen=${acct.settlement?.frozen} party=${acct.settlement?.party}`);
if (acct.settlement?.frozen) throw new Error("account frozen: contact Rocky operations");

const ws = new StreamClient([streamName(SYMBOL, "depth5")], WS_BASE);
ws.run((_stream, data) => {
  const d = data as { bids: [string, string][]; asks: [string, string][] };
  if (d.bids[0] && d.asks[0]) mid = (Number(d.bids[0][0]) + Number(d.asks[0][0])) / 2;
});

async function halt(): Promise<void> {
  halted = true;
  ws.stop();
  try {
    console.log("kill switch: cancel-all", (await c.cancelAll(SYMBOL)).length, "orders cancelled");
  } catch (e) {
    console.log("cancel-all failed:", e);
  }
}
process.on("SIGINT", () => void halt().then(() => process.exit(0)));
process.on("SIGTERM", () => void halt().then(() => process.exit(0)));

function ladder(ref: number, skewBps: number): Array<{ side: "BUY" | "SELL"; price: string; qty: string }> {
  const out: Array<{ side: "BUY" | "SELL"; price: string; qty: string }> = [];
  for (let i = 0; i < LEVELS; i++) {
    const off = (SPREAD_BPS / 2 + STEP_BPS * i) / 10_000;
    const bid = Math.floor((ref * (1 - off - skewBps / 10_000)) / tick) * tick;
    const ask = Math.ceil((ref * (1 + off - skewBps / 10_000)) / tick) * tick;
    for (const [side, px] of [["BUY", bid], ["SELL", ask]] as const) {
      let qty = Math.max(Math.ceil(QUOTE_NOTIONAL / px / step) * step, minQty);
      if (qty * px < minNotional) qty = Math.ceil(minNotional / px / step) * step + step;
      out.push({ side, price: px.toFixed(pxDp), qty: qty.toFixed(qtyDp) });
    }
  }
  return out;
}

async function requote(): Promise<void> {
  if (mid === null) return;
  const now = Date.now();
  for (const t of await c.myTrades(SYMBOL, 50)) {
    if (!seen.has(t.id)) {
      seen.add(t.id);
      if (t.time > now - 3_600_000) fillTimes.push(t.time);
    }
  }
  fillTimes = fillTimes.filter((x) => x > now - 3_600_000);
  const s = (await c.settlementsSummary(SYMBOL)).total;
  const failed = s.counts.failed ?? 0;
  const bal = (await c.balances())[f.baseAsset] ?? { free: "0", locked: "0" };
  const inv = Number(bal.free) + Number(bal.locked);
  console.log(`ref=${mid} inv=${inv} fills/1h=${fillTimes.length} failed=${failed} unsettled=${s.unsettledQuoteQty} weight=${c.usedWeight1m} orders/1m=${c.orderCount1m}`);

  if (fillTimes.length >= MAX_FILLS_PER_HOUR) {
    console.log("fill budget reached: each fill costs validator traffic; pulling quotes");
    await c.cancelAll(SYMBOL);
    return;
  }
  if (failed > 0) {
    console.log("failed settlement rows present: pulling quotes until ops clears them");
    await c.cancelAll(SYMBOL);
    return;
  }
  const skew = MAX_INVENTORY_BASE > 0 ? (inv / MAX_INVENTORY_BASE) * SPREAD_BPS : 0;
  let levels = ladder(mid, skew);
  if (inv >= MAX_INVENTORY_BASE) levels = levels.filter((l) => l.side === "SELL");
  else if (inv <= -MAX_INVENTORY_BASE) levels = levels.filter((l) => l.side === "BUY");

  await c.cancelAll(SYMBOL); // weight 1, not order-counted
  const stamp = Math.floor(now / 1000);
  for (const [i, l] of levels.entries()) {
    try {
      await c.placeOrder({ symbol: SYMBOL, side: l.side, quantity: l.qty, price: l.price, clientOrderId: `mm-${stamp}-${i}` });
    } catch (e) {
      if (e instanceof RockyError) {
        console.log(`  ${l.side} ${l.qty}@${l.price} rejected: ${e.code} ${e.msg}`);
        if (e.code === -2010 || e.code === -2012) return halt(); // frozen / not enrolled
      } else throw e;
    }
  }
}

while (!halted) {
  try {
    await requote();
  } catch (e) {
    console.log("requote error:", e);
    if (e instanceof RockyError && e.rateLimited) await sleep(10_000);
  }
  await sleep(REQUOTE_MS);
}

function dp(s: string): number {
  return s.includes(".") ? s.split(".")[1].replace(/0+$/, "").length : 0;
}
function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}
