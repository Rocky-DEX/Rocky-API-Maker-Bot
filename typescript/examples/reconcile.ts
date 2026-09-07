/** Settlement reconciliation: per-fill on-chain state and queue depth.
 * Run from cron; alarm on failed > 0.   npm run reconcile */
import { SYMBOL, makeClient } from "./_config.js";

const c = await makeClient();
const summary = await c.settlementsSummary();
console.log("total:", summary.total);
for (const s of summary.bySymbol) console.log(`  ${s.symbol}: ${JSON.stringify(s.counts)} unsettled=${s.unsettledQuoteQty}`);

console.log("\nunsettled rows (pending/processing/retry):");
for (const st of ["pending", "processing", "retry"]) {
  for (const r of await c.settlements(SYMBOL, st, 50)) {
    console.log(`  ${r.settlementStatus.padEnd(10)} attempts=${r.attempts} next=${r.nextAttemptTime} ${r.side} ${r.qty}@${r.price} order=${r.orderId} err=${r.lastError}`);
  }
}
const failed = await c.settlements(SYMBOL, "failed", 50);
if (failed.length) {
  console.log(`\n${failed.length} FAILED rows — Rocky operations are alerted; do not re-quote this inventory:`);
  for (const r of failed) console.log(`  trade=${r.tradeId} ${r.side} ${r.qty}@${r.price} err=${r.lastError}`);
}
console.log("\nlast confirmed deliveries (verify cantonUpdateId on Canton Scan):");
for (const r of await c.settlements(SYMBOL, "confirmed", 5)) console.log(`  ${r.side} ${r.qty}@${r.price} update=${r.cantonUpdateId}`);
