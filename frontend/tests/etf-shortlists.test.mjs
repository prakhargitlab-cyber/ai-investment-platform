import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import zlib from "node:zlib";
import {
  loadEtfModule, candidate, cycle, React, create, act, renderToStaticMarkup, textOf, button,
} from "./etf-test-helpers.mjs";

const m = loadEtfModule("lib/etf-radar-model");
const s = loadEtfModule("lib/etf-shortlists");
const { EtfShortlists } = loadEtfModule("components/etf-shortlists");
const { EtfRadarContent } = loadEtfModule("components/etf-radar");

const DATE = "2026-12-07";
const NOW = Date.parse(`${DATE}T12:00:00Z`);
const P2 = { policy_version: m.ETF_POLICY_VERSION, as_of: `${DATE}T11:00:00Z` };
const BUY_EMPTY = "No ETFs currently meet the verified Best to Buy criteria.";
const SELL_EMPTY = "No ETFs currently meet the verified Best to Sell criteria.";
const metric = (value, unit = "PERCENT") => ({ value, unit, quality: "VALID" });
const liquidity = (changes = {}, session = {}) => ({
  policy: m.ETF_POLICY_VERSION, provisional_volume_excluded: false, authoritative_recommendation: "OPPORTUNITY",
  provisional_inclusive_sensitivity: null, final_recommendation: "OPPORTUNITY", hold_reason: null,
  volume_session: { state: "COMPLETE", reason: "COMPLETED_SESSION_VERIFIED", session_date: DATE,
    source_timestamp: "07-Dec-2026 16:00:00", market_status: "Closed", ...session },
  ...changes,
});
/** Meets every criterion; each test removes exactly one. */
const buyable = (changes = {}) => candidate({
  peer_group: "EQUITY:nifty 50",
  screening_metrics: {
    ...Object.fromEntries(m.FUND_EVIDENCE.map((k) => [k, metric("0.2", k === "aum" ? "INR" : k === "expense_ratio" ? "PERCENT_PA" : "PERCENT")])),
    trading_volume: metric("500000", "UNITS"),
  },
  research_readiness: { observed: true, status: "READY", summary: { ready_for_analysis: true } },
  entry_inputs: { verified: true, current: true, premium_percent: "0.1" },
  entry_assessment: { classification: "FAVORABLE_ENTRY_ZONE", conditions: [] },
  actionable_recommendation: { status: "FAVORABLE_ENTRY_ZONE", is_actionable: true, explanation: "Verified" },
  source_references: [{ metric: "MARKET_PRICE", value: "101.25", as_of: DATE, provider: "NSE", url: "https://www.nseindia.in" }],
  positive_signals: ["LIQUIDITY"],
  liquidity_evidence: liquidity(),
  ...changes,
});
const many = (n, make) => Array.from({ length: n }, (_, i) => make({ global_instrument_id: `id-${String(i).padStart(3, "0")}`, symbol: `ETF${String(i).padStart(3, "0")}` }, i));
const norm = (rows, over = P2) => m.normalizeEtfCycle(cycle(rows, over));
const lists = (rows, over, context = {}) => s.buildShortlists(norm(rows, over), { now: NOW, ...context });
const sizes = (l) => [l.buy.length, l.sell.length, l.watch.length];
const scored = (score, confidence = "MEDIUM") => ({ ...candidate().rule_engine_result, overall_score: score, confidence });
const html = (rows, over, props = {}) => renderToStaticMarkup(React.createElement(EtfShortlists, { data: norm(rows, over), onAnalyze() {}, now: NOW, ...props }));

test("control: an ETF meeting every verified criterion is Best to Buy and nowhere else", () => {
  assert.deepEqual(sizes(lists([buyable()])), [1, 0, 0]);
  const out = html([buyable()]);
  assert.doesNotMatch(out, new RegExp(BUY_EMPTY));
  assert.match(out, /101\.25/);
  assert.match(out, /500,000 units \(completed session\)/);
  assert.match(out, /Market session 2026-12-07/);
});

const noSpread = { ...buyable().screening_metrics }; delete noSpread.bid_ask_spread;
for (const [name, changes, over] of [
  ["OPPORTUNITY alone", { actionable_recommendation: undefined, entry_inputs: undefined, entry_assessment: undefined, liquidity_evidence: undefined, screening_metrics: {}, research_readiness: undefined }],
  ["STRONG_OPPORTUNITY alone", { recommendation: "STRONG_OPPORTUNITY", actionable_recommendation: undefined }],
  ["WATCH with a favorable zone", { recommendation: "WATCH" }],
  ["provisional liquidity", { liquidity_evidence: liquidity({}, { state: "PROVISIONAL" }) }],
  ["conflicting liquidity", { liquidity_evidence: liquidity({}, { state: "CONFLICT" }) }],
  ["malformed liquidity state", { liquidity_evidence: liquidity({}, { state: "complete" }) }],
  ["absent (legacy) liquidity", { liquidity_evidence: undefined }],
  ["liquidity from another policy", { liquidity_evidence: liquidity({ policy: "P1" }) }],
  ["held liquidity", { liquidity_evidence: liquidity({ hold_reason: "LIQUIDITY_EVIDENCE_UNVERIFIED" }) }],
  ["missing spread", { screening_metrics: noSpread }],
  ["invalid spread", { screening_metrics: { ...noSpread, bid_ask_spread: { value: "0.2", unit: "PERCENT", quality: "UNAVAILABLE" } } }],
  ["missing fund evidence", { screening_metrics: { ...buyable().screening_metrics, aum: undefined } }],
  ["unaligned NAV and price", { entry_inputs: { verified: false, current: false } }],
  ["no recorded premium", { entry_inputs: { verified: true, current: true, premium_percent: null } }],
  ["no canonical identity", { global_instrument_id: null }],
  ["unverified peer group", { peer_group: "UNCLASSIFIED" }],
  ["blocking gate", { risk_gates: [{ gate_id: "EXTREME_ILLIQUIDITY", severity: "BLOCKING", category: "POOR_CHARACTERISTICS", triggered: true, reason: "x" }] }],
  ["unrecorded gates", { risk_gates: null }],
  ["no score", { rule_engine_result: null }],
  ["unready analysis", { research_readiness: { observed: true, status: "NOT_READY", summary: { ready_for_analysis: false } } }],
  ["stale session", { liquidity_evidence: liquidity({}, { session_date: "2026-12-05" }) }],
  ["future session", { liquidity_evidence: liquidity({}, { session_date: "2026-12-09" }) }],
  ["legacy cycle without a policy", {}, { as_of: P2.as_of }],
  ["cycle under an unknown policy", {}, { ...P2, policy_version: "ETF_LIQUIDITY_P1" }],
]) test(`not Best to Buy: ${name}`, () => {
  const rows = [buyable(changes)];
  assert.equal(lists(rows, over).buy.length, 0);
  assert.ok(html(rows, over).includes(BUY_EMPTY));
});

test("buy evidence ages out when the page is viewed later, with no new cycle", () => {
  const at = (day) => lists([buyable()], P2, { now: Date.parse(`${day}T12:00:00Z`) }).buy.length;
  assert.deepEqual(["2026-12-07", "2026-12-08", "2026-12-09"].map(at), [1, 1, 0]);
});

test("a price outside the verified session is not shown as an entry price, and no target is invented", () => {
  const out = html([buyable({ source_references: [{ metric: "MARKET_PRICE", value: "101.25", as_of: "2026-12-04" }] })]);
  assert.match(out, /Verified entry price<\/dt><dd>Not available/);
  assert.doesNotMatch(out, /101\.25|target|stop.?loss/i);
});

// --- Sell ---
const RULES = [
  { rule_id: "TEST_POSITION", rule_version: "1", scope: "POSITION", documentation: "test only" },
  { rule_id: "TEST_MARKET", rule_version: "1", scope: "MARKET", documentation: "test only" },
];
const exit = (changes = {}) => ({ rule_id: "TEST_POSITION", rule_version: "1", triggered: true, evidence_status: "VERIFIED", evidence_date: DATE, rationale: "Documented trigger met", ...changes });
const sellable = (signal = exit()) => candidate({ recommendation: "AVOID", rank: null, exit_signal: signal });
const held = { exitRules: RULES, verifiedHoldingIds: new Set(["synthetic-id-1"]) };

test("AVOID alone is never Sell; it is only risk-flagged research", () => {
  const l = lists([candidate({ recommendation: "AVOID", rank: null })], P2, held);
  assert.deepEqual(sizes(l), [0, 0, 1]);
  assert.equal(s.watchKind(l.watch[0]), "RISK_FLAGGED");
});
test("no exit rule is documented in production, so even a self-declared signal on a held ETF is not Sell", () => {
  assert.deepEqual(s.DOCUMENTED_EXIT_RULES, []);
  assert.equal(lists([sellable()], P2, { verifiedHoldingIds: held.verifiedHoldingIds }).sell.length, 0);
  assert.ok(html([sellable()]).includes(SELL_EMPTY));
});
test("a position-specific Sell needs both the applicable rule and a verified holding", () => {
  assert.equal(lists([sellable()], P2, held).sell.length, 1);
  assert.equal(lists([sellable()], P2, { exitRules: RULES }).sell.length, 0);
  assert.equal(lists([sellable()], P2, { exitRules: RULES, verifiedHoldingIds: new Set(["other"]) }).sell.length, 0);
  assert.equal(lists([sellable(exit({ rule_id: "TEST_MARKET" }))], P2, { exitRules: RULES }).sell.length, 1);
  assert.match(html([sellable()], P2, held), /Documented trigger met/);
});
for (const [name, signal] of [
  ["not triggered", exit({ triggered: false })], ["truthy but not true", exit({ triggered: "true" })],
  ["unverified evidence", exit({ evidence_status: "PROVISIONAL" })], ["stale evidence", exit({ evidence_date: "2026-12-01" })],
  ["undated evidence", exit({ evidence_date: null })], ["no rationale", exit({ rationale: null })],
  ["unknown rule", exit({ rule_id: "INVENTED" })], ["other rule version", exit({ rule_version: "2" })], ["malformed", "SELL"],
]) test(`exit signal rejected: ${name}`, () => assert.equal(lists([sellable(signal)], P2, held).sell.length, 0));
test("a legacy cycle cannot supply a Sell, and a Sell is never also a Buy", () => {
  assert.equal(lists([sellable()], {}, held).sell.length, 0);
  assert.deepEqual(sizes(lists([buyable({ exit_signal: exit() })], P2, held)), [0, 1, 0]);
});

// --- Watchlist ---
test("watchlist holds evaluated leads only, in a fixed priority, and never plain insufficient data", () => {
  const row = (id, changes) => candidate({ global_instrument_id: id, symbol: id, rank: null, ...changes });
  const l = lists([
    row("avoid", { recommendation: "AVOID" }),
    row("held", { recommendation: "INSUFFICIENT_DATA", liquidity_evidence: liquidity({ hold_reason: "LIQUIDITY_EVIDENCE_UNVERIFIED" }, { state: "PROVISIONAL" }) }),
    row("plain", { recommendation: "INSUFFICIENT_DATA" }),
    row("watch", { recommendation: "WATCH" }),
    row("opp", { recommendation: "OPPORTUNITY" }),
    row("failed", { disposition: "TECHNICAL_FAILURE", recommendation: "WATCH" }),
  ]);
  assert.deepEqual(sizes(l), [0, 0, 5 - 1]);
  assert.deepEqual(s.sortShortlist(l.watch, "priority").map((c) => c.symbol), ["opp", "watch", "held", "avoid"]);
});
test("watchlist shows score, risk, missing evidence, status and reason, and labels itself preliminary", () => {
  const out = html([candidate({ recommendation: "INSUFFICIENT_DATA", rank: null,
    missing_data: ["AUM", "COST", "NAV", "TRACKING_ERROR", "BENCHMARK_INDEX", "LIQUIDITY_EVIDENCE_UNVERIFIED"],
    risk_gates: [{ gate_id: "LIQUIDITY_EVIDENCE_PROVISIONAL", severity: "WARNING", triggered: true, reason: "x" }],
    liquidity_evidence: liquidity({ hold_reason: "LIQUIDITY_EVIDENCE_UNVERIFIED" }, { state: "PROVISIONAL" }) })]);
  for (const text of [/62\.5/, /liquidity evidence provisional/, /liquidity evidence unverified, aum, cost, nav and 2 more/,
    /Insufficient data/, /Classification withheld until completed-session volume is verified/, /These are not trade recommendations/])
    assert.match(out, text);
});

// --- Sorting, limit, navigation ---
test("sorting is deterministic whatever the input order, with ties broken by canonical id", () => {
  const rows = many(6, (id, i) => candidate({ ...id, rank: null, recommendation: "WATCH", rule_engine_result: scored([50, 70, 50, 70, 60, null][i], ["LOW", "HIGH", "HIGH", "LOW", "MEDIUM", "LOW"][i]) }));
  for (const [sort, expected] of [["score", "1 3 4 0 2 5"], ["confidence", "1 2 4 3 0 5"], ["symbol", "0 1 2 3 4 5"], ["priority", "1 3 4 0 2 5"]])
    for (const input of [rows, [...rows].reverse(), [rows[3], rows[0], rows[5], rows[1], rows[4], rows[2]]])
      assert.equal(s.sortShortlist(norm(input).candidates, sort).map((c) => Number(c.symbol.slice(3))).join(" "), expected, sort);
});
const cards = (tree, id) => tree.root.findByProps({ className: `etf-shortlist etf-shortlist-${id}` }).findAllByType("li");
const render = async (element) => { let tree; await act(async () => { tree = create(element); }); return tree; };

test("top five, then View more, then Show fewer", async () => {
  const tree = await render(React.createElement(EtfShortlists, { data: norm(many(12, (id) => buyable(id))), onAnalyze() {}, now: NOW }));
  const counts = [cards(tree, "buy").length];
  for (const label of ["View more", "View more", "Show fewer"]) {
    await act(async () => button(tree, label).props.onClick());
    counts.push(cards(tree, "buy").length);
  }
  assert.deepEqual(counts, [5, 10, 12, 5]);
  assert.match(textOf(tree), /Showing 5 of 12/);
});
test("exactly five candidates offer no View more", async () => {
  const tree = await render(React.createElement(EtfShortlists, { data: norm(many(5, (id) => buyable(id))), onAnalyze() {}, now: NOW }));
  assert.equal(cards(tree, "buy").length, 5);
  assert.equal(button(tree, "View more"), undefined);
});
test("changing the sort reorders the visible cards", async () => {
  const rows = many(3, (id, i) => candidate({ ...id, rank: null, recommendation: "WATCH", rule_engine_result: scored(40 + i) }));
  const tree = await render(React.createElement(EtfShortlists, { data: norm(rows), onAnalyze() {}, now: NOW }));
  const symbols = () => cards(tree, "watch").map((n) => n.findByProps({ className: "etf-symbol-button" }).children.join(""));
  assert.deepEqual(symbols(), ["ETF002", "ETF001", "ETF000"]);
  await act(async () => tree.root.findByType("select").props.onChange({ target: { value: "symbol" } }));
  assert.deepEqual(symbols(), ["ETF000", "ETF001", "ETF002"]);
});
test("each ETF opens the existing detail view on the dashboard", async () => {
  const tree = await render(React.createElement(EtfRadarContent, { data: cycle([candidate({ recommendation: "WATCH", rank: null })], P2) }));
  const open = tree.root.findByProps({ "aria-label": "Open analysis for SYNTHETICETF" });
  await act(async () => open.props.onClick());
  assert.match(textOf(tree), /ETF analysis · SYNTHETICETF/);
  assert.ok(tree.root.findByProps({ "data-chart-instrument": "synthetic-id-1" }));
});

// --- Page ---
test("the three views are separate, labelled sections with cycle context", () => {
  const out = html([]);
  assert.deepEqual([...out.matchAll(/aria-labelledby="etf-shortlist-(\w+)"/g)].map((x) => x[1]), ["buy", "sell", "watch"]);
  for (const text of [BUY_EMPTY, SELL_EMPTY, "synthetic-cycle", P2.as_of, m.ETF_POLICY_VERSION, "0 completed, 0 provisional"]) assert.ok(out.includes(text), text);
  assert.doesNotMatch(out, /<li/);
  assert.doesNotMatch(out, /Historical cycle/);
});
test("legacy cycles are marked historical and keep rendering", () => {
  const out = renderToStaticMarkup(React.createElement(EtfRadarContent, { data: cycle([candidate()]) }));
  for (const text of ["Historical cycle", "Not recorded (before P2)", "1 not recorded", BUY_EMPTY, SELL_EMPTY, "Unverified opportunity"]) assert.ok(out.includes(text), text);
});
test("policy version and exit signal survive repeated validation; malformed values become absent", () => {
  const once = norm([sellable()]);
  const twice = m.normalizeEtfCycle(once);
  assert.equal(twice.policy_version, m.ETF_POLICY_VERSION);
  assert.deepEqual(twice.candidates[0].exit_signal, exit());
  assert.deepEqual(m.normalizeEtfCycle(norm([buyable()])).candidates[0].liquidity_evidence, norm([buyable()]).candidates[0].liquidity_evidence);
  assert.equal(norm([], { policy_version: 2 }).policy_version, null);
  assert.equal(norm([sellable({ triggered: true })]).candidates[0].exit_signal, null);
});
test("responsive styles let cards reflow to one column without overflowing", () => {
  const css = fs.readFileSync(new URL("../app/styles.css", import.meta.url), "utf8");
  assert.match(css, /\.etf-shortlist-cards \{[^}]*auto-fill, minmax\(min\(100%, 290px\), 1fr\)/);
  assert.match(css, /@media \(max-width: 480px\) \{\s*\.etf-shortlist-cards dl/);
});

// --- Frozen cycle d6cf4d0a ---
const FIXTURE = new URL("../../ai/research-engine/tests/fixtures/etf_cycle_d6cf4d0a_evaluated_329.json.gz", import.meta.url);
test("the frozen 329-ETF cycle yields no actionable candidates, as published or under P2", { skip: !fs.existsSync(FIXTURE) }, () => {
  const frozen = JSON.parse(zlib.gunzipSync(fs.readFileSync(FIXTURE)));
  assert.equal(frozen.length, 329);
  const rows = (extra) => frozen.map((v) => ({ global_instrument_id: v.gid, symbol: v.symbol, disposition: "EVALUATED", reason: "EVALUATED",
    recommendation: v.stored, peer_group: v.peer_group, risk_gates: v.risk_gates, rule_engine_result: v.rule_engine_result,
    missing_data: v.missing_data, ...extra(v) }));
  const legacy = lists(rows(() => ({})), {}, { now: NOW });
  assert.deepEqual(sizes(legacy), [0, 0, 254]); // every stored outcome except 75 plain insufficient-data results
  // P2: no favorable class survives; held classifications stay research-only. The stored 69 favorables are the worst case.
  const provisional = rows(() => ({ liquidity_evidence: liquidity({}, { state: "PROVISIONAL" }) }));
  assert.deepEqual(sizes(lists(provisional)).slice(0, 2), [0, 0]);
  const out = html(provisional);
  assert.ok(out.includes(BUY_EMPTY) && out.includes(SELL_EMPTY));
  assert.equal((out.match(/aria-label="Open analysis/g) ?? []).length, 5);
});
