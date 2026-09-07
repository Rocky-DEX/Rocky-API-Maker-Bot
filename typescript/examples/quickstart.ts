/** First contact: public data, signed account read, one resting order placed
 * and cancelled, fills and settlement state.   npm run quickstart */
import { RockyError } from "../src/index.js";
import { SYMBOL, makeClient } from "./_config.js";

const c = await makeClient();
console.log("clock offset ms:", c.clockOffsetMs);

const f = await c.symbolFilters(SYMBOL);
console.log("filters:", f);

const book = await c.depth(SYMBOL, 5);
const bestBid = book.bids[0]?.[0];
console.log("best bid:", bestBid, "best ask:", book.asks[0]?.[0]);

const acct = await c.account();
console.log("segment:", acct.settlement, "canTrade:", acct.canTrade);
for (const b of acct.balances) if (b.free !== "0" || b.locked !== "0") console.log(`  ${b.asset}: free=${b.free} locked=${b.locked}`);

if (!bestBid) throw new Error("empty book; nothing to quote against");

// Decimal arithmetic without a library: work in integer ticks/steps.
const tick = Number(f.tickSize), step = Number(f.stepSize);
const price = (Math.floor((Number(bestBid) * 0.8) / tick) * tick).toFixed(decimals(f.tickSize));
let qty = Math.ceil(((Number(f.minNotional) / Number(price)) * 1.05) / step + 1) * step;
qty = Math.max(qty, Number(f.minQty));
const ack = await c.placeOrder({ symbol: SYMBOL, side: "BUY", quantity: qty.toFixed(decimals(f.stepSize)), price, clientOrderId: "quickstart-1" });
console.log("placed:", ack.orderId, ack.status, "order-count-1m:", c.orderCount1m);

console.log("open:", (await c.openOrders(SYMBOL)).map((o) => o.orderId));
try {
  console.log("cancel:", (await c.cancelOrder(SYMBOL, ack.orderId)).status);
} catch (e) {
  if (!(e instanceof RockyError) || !e.unknownOrder) throw e;
  console.log("order already gone (filled or cancelled)");
}

console.log("last fills:");
for (const t of await c.myTrades(SYMBOL, 5)) {
  console.log(`  ${t.time} ${t.isBuyer ? "BUY" : "SELL"} ${t.qty}@${t.price} order=${t.orderId} settlement=${t.settlementStatus}`);
}
console.log("settlement summary:", (await c.settlementsSummary(SYMBOL)).total);
console.log("used weight 1m:", c.usedWeight1m);

function decimals(s: string): number {
  return s.includes(".") ? s.split(".")[1].replace(/0+$/, "").length : 0;
}
