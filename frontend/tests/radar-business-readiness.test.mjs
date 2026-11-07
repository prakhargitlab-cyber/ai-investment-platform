// Synthetic read-only readiness and explicitly mocked initialization; no live APIs.
import test from "node:test";
import assert from "node:assert/strict";
import { React, create, act, loadEtfModule, readinessReport, cycle, button, textOf } from "./etf-test-helpers.mjs";
const READ = "/api/v1/research/radars/readiness";
const INIT = "/api/v1/market-universe/india/nse-etf/initialize";
const EQUITY_CURRENT = { generated_at: null, best_buy_today: null, top_short_term: [], top_long_term: [], previous_recommendations: [] };
const settle = async fn => { await act(async () => { fn?.(); await Promise.resolve(); }); };
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const runLabel = kind => kind === "ETF" ? "Run full NSE ETF Radar" : "Run Equity Radar";
const blocked = (status = "BLOCKED") => ({ status, can_submit: false, canonical_count: 0,
  codes: [{ code: "ETF_CANONICAL_UNIVERSE_EMPTY", message: "Canonical identities are not initialized.", retryable: true }] });
async function mount(t, kind, { report = readinessReport(), roles = ["ADMIN"], onRequest } = {}) {
  const calls = [];
  const request = async (path, init) => {
    calls.push({ path, init });
    const custom = onRequest?.(path, init);
    if (custom !== undefined) return custom;
    if (path === READ) return report;
    if (path.endsWith("/cycles?limit=1")) return { cycles: [], active_cycle: null };
    if (path.endsWith("/current")) return kind === "ETF" ? cycle() : EQUITY_CURRENT;
    throw new Error("Unexpected synthetic request");
  };
  const module = loadEtfModule(kind === "ETF" ? "components/etf-radar" : "components/opportunity-radar", request);
  const Component = kind === "ETF" ? module.EtfRadar : module.OpportunityRadar;
  let tree;
  await settle(() => { tree = create(React.createElement(Component, { roles, heldIds: [], watchlistedIds: [] })); });
  t.after(async () => { await settle(() => tree.unmount()); });
  return { tree, calls };
}
const { parseRadarReadiness } = loadEtfModule("lib/radar-readiness");
test("readiness preserves zero identities and independent Equity/ETF status", () => {
  const value = parseRadarReadiness(readinessReport({ ETF: blocked("INITIALIZING") }));
  assert.equal(value.radars.ETF.canonical_count, 0);
  assert.equal(value.radars.EQUITY.can_submit, true);
  assert.equal(value.radars.ETF.can_submit, false);
});
test("unknown canonical count stays unavailable with actionable diagnostics", async t => {
  const fixture = await mount(t, "ETF", { report: readinessReport({ ETF: { ...blocked("FAILED"), canonical_count: null,
    codes: [{ code: "CANONICAL_READINESS_UNAVAILABLE", message: "Canonical readiness could not be read.", retryable: true }] } }) });
  assert.match(textOf(fixture.tree), /Canonical count unavailable/);
  assert.match(textOf(fixture.tree), /CANONICAL_READINESS_UNAVAILABLE/);
  assert.doesNotMatch(textOf(fixture.tree), /0 canonical instruments/);
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
});
for (const mutation of [value => delete value.radars, value => value.radars.ETF = null,
  value => value.radars.ETF.canonical_count = null, value => value.radars.ETF.canonical_count = -1,
  value => value.radars.ETF.canonical_count = false, value => value.radars.ETF.can_submit = "true",
  value => value.radars.ETF.status = "UNKNOWN", value => value.checked_at = "2026-11-07",
  value => value.radars.ETF.can_submit = false, value => value.radars.ETF.canonical_count = 0,
  value => value.radars.ETF.codes = [{ code: "READY_CONFLICT", message: "unexpected", retryable: false }],
  value => value.radars.ETF.active_cycle_id = { bad: true },
  value => value.radars.ETF.active_cycle_id = "active-cycle",
  value => value.radars.ETF = { ...blocked(), codes: [{ code: "ETF_INITIALIZATION_FAILED", message: "x".repeat(301), retryable: true }] },
  value => value.radars.ETF = { ...blocked(), codes: Array.from({ length: 65 }, () => blocked().codes[0]) },
  value => value.radars.ETF.codes = null, value => value.radars.ETF.codes = [{ code: "<script>", message: "bad", retryable: true }]]) {
  test(`malformed readiness fails closed: ${mutation.toString()}`, () => {
    const value = readinessReport(); mutation(value); assert.throws(() => parseRadarReadiness(value), /RESPONSE_INVALID/);
  });
}
for (const kind of ["EQUITY", "ETF"]) {
  for (const status of ["INITIALIZING", "BLOCKED", "FAILED"]) {
    test(`${kind} ${status} disables run and exposes real codes without automatic initialization`, async t => {
      const fixture = await mount(t, kind, { report: readinessReport({ [kind]: blocked(status) }) });
      assert.equal(button(fixture.tree, runLabel(kind)).props.disabled, true);
      await settle(() => button(fixture.tree, runLabel(kind)).props.onClick());
      assert.match(textOf(fixture.tree), /CANONICAL_UNIVERSE_EMPTY/);
      assert.match(textOf(fixture.tree), /0 canonical instruments reported/);
      assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
    });
  }
  test(`${kind} pending readiness blocks handler; READY permits only explicit run`, async t => {
    const pending = deferred();
    const fixture = await mount(t, kind, { onRequest: (path, init) => path === READ ? pending.promise
      : init?.method === "POST" ? Promise.reject({ status: 503 }) : undefined });
    assert.equal(button(fixture.tree, runLabel(kind)).props.disabled, true);
    await settle(() => button(fixture.tree, runLabel(kind)).props.onClick());
    assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
    await settle(() => pending.resolve(readinessReport()));
    assert.equal(button(fixture.tree, runLabel(kind)).props.disabled, false);
    await settle(() => button(fixture.tree, runLabel(kind)).props.onClick());
    const posts = fixture.calls.filter(call => call.init?.method === "POST");
    assert.equal(posts.length, 1);
    assert.equal(posts[0].path, kind === "ETF" ? "/api/v1/etf-radar/full-universe-cycles" : "/api/v1/research/opportunities/cycles");
  });
  for (const failure of [Promise.reject({ status: 503, message: "PRIVATE_RESPONSE" }), Promise.resolve({ status: "READY" })]) {
    // Attach before mounting to avoid an unhandled rejection between test turns.
    failure.catch(() => {});
    test(`${kind} unavailable or invalid readiness keeps published research and blocks execution`, async t => {
      const fixture = await mount(t, kind, { onRequest: path => path === READ ? failure : undefined });
      assert.equal(button(fixture.tree, runLabel(kind)).props.disabled, true);
      assert.match(textOf(fixture.tree), /RADAR_READINESS_UNAVAILABLE/);
      assert.doesNotMatch(textOf(fixture.tree), /PRIVATE_RESPONSE/);
      assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
      if (kind === "ETF") assert.match(textOf(fixture.tree), /ETF research/);
    });
  }
}
test("a contradictory can_submit does not override blocked business status", async t => {
  const fixture = await mount(t, "ETF", { report: readinessReport({ ETF: { ...blocked(), can_submit: true } }) });
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
});
test("readiness retry immediately disables run and never initializes data", async t => {
  const pending = deferred(); let reads = 0;
  const fixture = await mount(t, "ETF", { onRequest: path => path === READ
    ? (++reads === 1 ? Promise.resolve(readinessReport()) : pending.promise) : undefined });
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, false);
  await settle(() => button(fixture.tree, "Retry readiness").props.onClick());
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
  await settle(() => pending.reject({ status: 503 }));
  assert.match(textOf(fixture.tree), /RADAR_READINESS_UNAVAILABLE/);
  assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
});
for (const kind of ["EQUITY", "ETF"]) for (const status of ["COMPLETED", "CANCELLED"]) {
  test(`${kind} observed ${status} refreshes active-cycle readiness once without starting work`, async t => {
    const previousWindow = globalThis.window;
    const id = "00000000-0000-0000-0000-000000000055";
    globalThis.window = { sessionStorage: { getItem: () => id, removeItem() {} } };
    t.after(() => { if (previousWindow === undefined) delete globalThis.window; else globalThis.window = previousWindow; });
    const pending = deferred(); let reads = 0;
    const fixture = await mount(t, kind, { onRequest: path => {
      if (path === READ) return Promise.resolve(++reads === 1
        ? readinessReport({ [kind]: { ...blocked(), canonical_count: 2, active_cycle_id: id,
          codes: [{ code: "RADAR_ACTIVE_CYCLE", message: "An execution is active.", retryable: true }] } }) : readinessReport());
      if (path.endsWith("/cycles?limit=1")) return Promise.resolve({ cycles: [], active_cycle: { cycle_id: id, status: "RUNNING" } });
      if (path.endsWith("/status")) return pending.promise;
    } });
    assert.equal(button(fixture.tree, runLabel(kind))?.props.disabled ?? button(fixture.tree, "Running…").props.disabled, true);
    await settle(() => pending.resolve({ status }));
    assert.equal(reads, 2);
    assert.equal(button(fixture.tree, runLabel(kind)).props.disabled, false);
    assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
  });
}
test("retained terminal Equity history does not trigger an extra readiness request", async t => {
  let reads = 0;
  const fixture = await mount(t, "EQUITY", { onRequest: path => {
    if (path === READ) { reads++; return Promise.resolve(readinessReport()); }
    if (path.endsWith("/cycles?limit=1")) return Promise.resolve({ active_cycle: null, cycles: [{ cycle_id: "old", status: "COMPLETED" }] });
    if (path.endsWith("/status")) return Promise.resolve({ status: "COMPLETED" });
  } });
  assert.equal(reads, 1);
  assert.equal(button(fixture.tree, runLabel("EQUITY")).props.disabled, false);
});
test("structured prequeue readiness refusal remains readable and refreshes server diagnostics", async t => {
  let reads = 0;
  const fixture = await mount(t, "EQUITY", { onRequest: (path, init) => path === READ
    ? Promise.resolve(++reads === 1 ? readinessReport() : readinessReport({ EQUITY: blocked() }))
    : init?.method === "POST" ? Promise.reject({ status: 409, message: { code: "RADAR_NOT_READY", readiness: blocked() } }) : undefined });
  await settle(() => button(fixture.tree, runLabel("EQUITY")).props.onClick());
  assert.equal(reads, 2);
  assert.match(textOf(fixture.tree), /CANONICAL_UNIVERSE_EMPTY/);
  assert.match(textOf(fixture.tree), /Review the refreshed diagnostics/);
  assert.equal(button(fixture.tree, runLabel("EQUITY")).props.disabled, true);
});
test("ordinary users cannot initialize ETF reference data", async t => {
  const fixture = await mount(t, "ETF", { roles: ["USER"], report: readinessReport({ ETF: blocked() }) });
  assert.equal(button(fixture.tree, "Initialize / retry ETF reference data"), undefined);
  assert.equal(button(fixture.tree, runLabel("ETF")), undefined);
  assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
});
for (const changes of [
  { active_cycle_id: "00000000-0000-0000-0000-000000000007" },
  { codes: [{ code: "RECOVERY_PAUSED", message: "Manual execution is not authorized.", retryable: false }] },
]) {
  test(`initialization is unavailable for an active cycle or unrelated execution block: ${JSON.stringify(changes)}`, async t => {
    const fixture = await mount(t, "ETF", { report: readinessReport({ ETF: { ...blocked(), ...changes } }) });
    assert.equal(button(fixture.tree, "Initialize / retry ETF reference data"), undefined);
    assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
    assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
  });
}
test("administrator initialization requires confirmation, deduplicates clicks, rechecks and never starts research", async t => {
  const pending = deferred(); let reads = 0;
  const fixture = await mount(t, "ETF", { onRequest: (path, init) => path === READ
    ? Promise.resolve(++reads === 1 ? readinessReport({ ETF: blocked() }) : readinessReport())
    : path === INIT && init?.method === "POST" ? pending.promise : undefined });
  await settle(() => button(fixture.tree, "Initialize / retry ETF reference data").props.onClick());
  assert.equal(fixture.calls.filter(call => call.init?.method).length, 0);
  await settle(() => button(fixture.tree, "Cancel initialization").props.onClick());
  assert.equal(button(fixture.tree, "Confirm ETF initialization"), undefined);
  await settle(() => button(fixture.tree, "Initialize / retry ETF reference data").props.onClick());
  const confirm = button(fixture.tree, "Confirm ETF initialization").props.onClick;
  await settle(() => { confirm(); confirm(); });
  assert.equal(fixture.calls.filter(call => call.init?.method === "POST").length, 1);
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
  await settle(() => pending.resolve({ status: "READY" }));
  assert.equal(reads, 2);
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, false);
  assert.deepEqual(fixture.calls.filter(call => call.init?.method).map(call => call.path), [INIT]);
});
test("HTTP success from initialization cannot manufacture business readiness", async t => {
  const fixture = await mount(t, "ETF", { report: readinessReport({ ETF: blocked("FAILED") }),
    onRequest: (path, init) => path === INIT && init?.method === "POST" ? Promise.resolve({ status: "FAILED" }) : undefined });
  await settle(() => button(fixture.tree, "Initialize / retry ETF reference data").props.onClick());
  await settle(() => button(fixture.tree, "Confirm ETF initialization").props.onClick());
  assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
  assert.match(textOf(fixture.tree), /ETF_CANONICAL_UNIVERSE_EMPTY/);
  assert.equal(fixture.calls.filter(call => call.path === READ).length, 2);
  assert.deepEqual(fixture.calls.filter(call => call.init?.method).map(call => call.path), [INIT]);
});
for (const [status, message] of [[403, /Administrator access is required/], [409, /already running/],
  [404, /could not be completed/], [503, /could not be completed/]]) {
  test(`initialization ${status} stays blocked, refreshes diagnostics and emits no cycle`, async t => {
    const fixture = await mount(t, "ETF", { report: readinessReport({ ETF: blocked() }), onRequest: (path, init) =>
      path === INIT && init?.method === "POST" ? Promise.reject({ status, message: "PRIVATE_RESPONSE" }) : undefined });
    await settle(() => button(fixture.tree, "Initialize / retry ETF reference data").props.onClick());
    await settle(() => button(fixture.tree, "Confirm ETF initialization").props.onClick());
    assert.match(textOf(fixture.tree), message);
    assert.doesNotMatch(textOf(fixture.tree), /PRIVATE_RESPONSE/);
    assert.equal(button(fixture.tree, runLabel("ETF")).props.disabled, true);
    assert.equal(fixture.calls.filter(call => call.path === READ).length, 2);
    assert.deepEqual(fixture.calls.filter(call => call.init?.method).map(call => call.path), [INIT]);
  });
}
