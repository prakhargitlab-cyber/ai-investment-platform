// Synthetic GET responses only; no live initialization or research execution.
import test from "node:test";
import assert from "node:assert/strict";
import { React, create, act, loadEtfModule, readinessReport, cycle, button, textOf } from "./etf-test-helpers.mjs";

const READ = "/api/v1/research/radars/readiness";
const RUN = "Run full NSE ETF Radar";
const STORAGE = "aip.etfRadar.activeCycleId";
const CURRENT = "Current ETF canonical initialization and run readiness";
const PREVIOUS = "Recorded ETF research cycle";
const settle = async fn => { await act(async () => { fn?.(); await Promise.resolve(); }); };
const textWithin = node => node.children.map(child => typeof child === "string" ? child : textWithin(child)).join("");
const blocked = status => ({ status, can_submit: false, canonical_count: 0,
  codes: [{ code: "ETF_CANONICAL_UNIVERSE_EMPTY", message: "Canonical identities are not initialized.", retryable: true }] });

async function mount(t, { report = readinessReport(), historicalStatus = null, readinessFailure = false, pollFailure = false } = {}) {
  const previousWindow = globalThis.window;
  const storage = new Map(historicalStatus ? [[STORAGE, "recorded-cycle"]] : []);
  globalThis.window = { sessionStorage: {
    getItem: key => storage.get(key) ?? null,
    removeItem: key => storage.delete(key),
  } };
  t.after(() => { if (previousWindow === undefined) delete globalThis.window; else globalThis.window = previousWindow; });
  const calls = [];
  const { EtfRadar } = loadEtfModule("components/etf-radar", async (path, init) => {
    calls.push({ path, init });
    if (path === READ) {
      if (readinessFailure) throw { status: 503, message: "PRIVATE_RESPONSE" };
      return report;
    }
    if (path === "/api/v1/etf-radar/current") return cycle();
    if (path === "/api/v1/etf-radar/cycles/recorded-cycle/status") {
      if (pollFailure) throw { status: 503 };
      return { status: historicalStatus, created_at: "2026-11-01T09:00:00Z", updated_at: "2026-11-01T09:01:00Z",
        error_code: historicalStatus === "FAILED" ? "ETF_CANONICAL_UNIVERSE_EMPTY" : null };
    }
    throw new Error("Unexpected synthetic request");
  });
  let tree;
  await settle(() => { tree = create(React.createElement(EtfRadar, { roles: ["ADMIN"] })); });
  t.after(async () => { await settle(() => tree.unmount()); });
  return { tree, calls, storage };
}

test("current READY is distinct from a stored failed cycle and its initialization error", async t => {
  const fixture = await mount(t, { historicalStatus: "FAILED" });
  const current = textWithin(fixture.tree.root.findByProps({ "aria-label": CURRENT }));
  const previous = textWithin(fixture.tree.root.findByProps({ "aria-label": PREVIOUS }));
  assert.match(current, /ready/);
  assert.doesNotMatch(current, /ETF_CANONICAL_UNIVERSE_EMPTY|failed/);
  assert.match(previous, /ETF CANONICAL UNIVERSE EMPTY/);
  assert.match(previous, /Recorded failure code: ETF_CANONICAL_UNIVERSE_EMPTY/);
  assert.equal(fixture.tree.root.findByProps({ "aria-label": PREVIOUS }).findByType("time").props.dateTime,
    "2026-11-01T09:01:00Z");
  assert.match(previous, /recorded cycle.*current canonical initialization/i);
  assert.match(textOf(fixture.tree), /Evidence readiness/);
  assert.equal(button(fixture.tree, RUN).props.disabled, false);
  assert.equal(button(fixture.tree, "Initialize / retry ETF reference data"), undefined);
  assert.equal(fixture.storage.has(STORAGE), false);
  assert.equal(fixture.calls.some(call => call.init?.method), false);
});

for (const status of ["INITIALIZING", "BLOCKED", "FAILED"]) {
  test(`current ${status} remains visible and disabled beside an old failed cycle`, async t => {
    const fixture = await mount(t, { report: readinessReport({ ETF: blocked(status) }), historicalStatus: "FAILED" });
    const current = textWithin(fixture.tree.root.findByProps({ "aria-label": CURRENT }));
    assert.match(current, new RegExp(status.toLowerCase()));
    assert.match(current, /ETF_CANONICAL_UNIVERSE_EMPTY/);
    assert.equal(button(fixture.tree, RUN).props.disabled, true);
    await settle(() => button(fixture.tree, RUN).props.onClick());
    assert.match(textOf(fixture.tree), /ETF research/);
    assert.equal(fixture.calls.some(call => call.init?.method), false);
  });
}

for (const failure of ["network", "unknown-status"]) {
  test(`current ${failure} cannot reuse READY from results or historical cycle status`, async t => {
    const fixture = await mount(t, { historicalStatus: "FAILED", readinessFailure: failure === "network",
      report: readinessReport({ ETF: { ...blocked("UNKNOWN") } }) });
    const current = textWithin(fixture.tree.root.findByProps({ "aria-label": CURRENT }));
    assert.match(current, /RADAR_READINESS_UNAVAILABLE/);
    assert.doesNotMatch(current, /PRIVATE_RESPONSE/);
    assert.equal(button(fixture.tree, RUN).props.disabled, true);
    assert.match(textOf(fixture.tree), /ETF CANONICAL UNIVERSE EMPTY/);
    assert.match(textOf(fixture.tree), /ETF research/);
    assert.equal(fixture.calls.some(call => call.init?.method), false);
  });
}

test("a recovered cycle with an unavailable status remains active and blocks Run", async t => {
  const fixture = await mount(t, { historicalStatus: "FAILED", pollFailure: true });
  assert.match(textOf(fixture.tree), /Could not refresh status/);
  assert.equal(button(fixture.tree, "Running…").props.disabled, true);
  assert.match(textOf(fixture.tree), /ETF research/);
  assert.equal(fixture.calls.some(call => call.init?.method), false);
});

test("a stored completed cycle keeps current readiness and published results accessible", async t => {
  const fixture = await mount(t, { historicalStatus: "COMPLETED" });
  assert.ok(fixture.tree.root.findByProps({ "aria-label": PREVIOUS }));
  assert.match(textOf(fixture.tree), /ETF research/);
  assert.equal(button(fixture.tree, RUN).props.disabled, false);
  assert.equal(fixture.calls.some(call => call.init?.method), false);
});
