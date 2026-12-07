// Synthetic responses only: no live cycle, provider or cancellation is ever issued.
import test from "node:test";
import assert from "node:assert/strict";
import { React, create, act, loadEtfModule, readinessReport, cycle, button, textOf } from "./etf-test-helpers.mjs";

const ID = "0058381b-c212-47c5-bc42-d8ba0f85e73f";
const STORAGE = "aip.etfRadar.activeCycleId";
const STATUS = `/api/v1/etf-radar/cycles/${ID}/status`;
const CANCEL = `/api/v1/etf-radar/cycles/${ID}/cancel`;
const settle = async fn => { await act(async () => { fn?.(); await Promise.resolve(); await Promise.resolve(); }); };
const textWithin = node => node.children.map(c => typeof c === "string" ? c : textWithin(c)).join("");
const baselineDone = { phase: "BASELINE", baseline_failed: 0, overall_percentage: null,
  stages: [{ phase: "BASELINE", completed: 367, total: 367, percentage: 100 }] };

async function mount(t, { roles = ["ADMIN"], status = { status: "RUNNING", authoritative_progress: baselineDone,
    etf_phase_progress: { overall_percentage: null, current_phase: "HISTORY_ONBOARDING" } }, cancel } = {}) {
  const previousWindow = globalThis.window;
  const storage = new Map([[STORAGE, ID]]);
  globalThis.window = { sessionStorage: { getItem: k => storage.get(k) ?? null, removeItem: k => storage.delete(k) } };
  t.after(() => { if (previousWindow === undefined) delete globalThis.window; else globalThis.window = previousWindow; });
  const calls = [];
  const state = { status };
  const { EtfRadar } = loadEtfModule("components/etf-radar", async (path, init) => {
    calls.push({ path, method: init?.method ?? "GET" });
    if (path === "/api/v1/research/radars/readiness") return readinessReport();
    if (path === "/api/v1/etf-radar/current") return cycle();
    if (path === STATUS) return { created_at: "2026-12-06T09:00:00Z", updated_at: "2026-12-06T09:30:00Z", ...state.status };
    if (path === CANCEL && init?.method === "DELETE") return cancel ? cancel() : { status: "CANCEL_REQUESTED" };
    throw new Error("Unexpected synthetic request " + path);
  });
  let tree;
  await settle(() => { tree = create(React.createElement(EtfRadar, { roles })); });
  t.after(async () => { await settle(() => tree.unmount()); });
  return { tree, calls, state };
}
const cancelCalls = f => f.calls.filter(c => c.path === CANCEL);

test("only ADMIN sees Cancel Radar, and only for an active cycle", async t => {
  assert.ok(button((await mount(t)).tree, "Cancel Radar"));
  assert.equal(button((await mount(t, { roles: ["USER"] })).tree, "Cancel Radar"), undefined);
  assert.equal(button((await mount(t, { status: { status: "FAILED", error_code: "ETF_REQUEST_BUDGET_EXHAUSTED" } })).tree, "Cancel Radar"), undefined);
  assert.equal(button((await mount(t, { status: { status: "CANCELLED" } })).tree, "Cancel Radar"), undefined);
});

test("confirmation names the cycle and nothing is sent until it is confirmed; Keep running aborts", async t => {
  const f = await mount(t);
  await settle(() => button(f.tree, "Cancel Radar").props.onClick());
  const dialog = f.tree.root.findByProps({ "aria-label": "Confirm ETF cycle cancellation" });
  assert.ok(textWithin(dialog).includes(ID));
  assert.equal(cancelCalls(f).length, 0);
  await settle(() => button(f.tree, "Keep running").props.onClick());
  assert.equal(cancelCalls(f).length, 0);
  assert.ok(button(f.tree, "Cancel Radar"));
});

test("confirming sends exactly one DELETE (never GET) and shows Cancelling… while polling continues", async t => {
  let release;
  const f = await mount(t, { cancel: () => new Promise(resolve => { release = () => resolve({ status: "CANCEL_REQUESTED" }); }) });
  await settle(() => button(f.tree, "Cancel Radar").props.onClick());
  const confirm = button(f.tree, "Confirm cancellation");
  await settle(() => { confirm.props.onClick(); confirm.props.onClick(); });
  assert.deepEqual(cancelCalls(f), [{ path: CANCEL, method: "DELETE" }]);
  assert.match(textOf(f.tree), /Cancelling…/);
  assert.equal(button(f.tree, "Confirm cancellation"), undefined);
  assert.equal(button(f.tree, "Cancel Radar"), undefined);
  await settle(() => release());
  assert.equal(cancelCalls(f).length, 1);
  assert.match(textOf(f.tree), /Cancelling…/);
  assert.equal(f.calls.some(c => c.path === CANCEL && c.method === "GET"), false);
});

for (const [status, pattern] of [[401, /session has expired/], [403, /Only administrators/], [404, /not found/],
    [405, /405/], [409, /cannot be cancelled in its current state/], [503, /could not be confirmed/], [undefined, /could not be confirmed/]]) {
  test(`cancel failure ${status ?? "timeout"} is reported without claiming cancellation`, async t => {
    const f = await mount(t, { cancel: () => { throw { status, message: "PRIVATE_BODY" }; } });
    await settle(() => button(f.tree, "Cancel Radar").props.onClick());
    await settle(() => button(f.tree, "Confirm cancellation").props.onClick());
    const text = textOf(f.tree);
    assert.match(text, pattern);
    assert.doesNotMatch(text, /PRIVATE_BODY|Cancelling…/);
    assert.ok(button(f.tree, "Cancel Radar"), "the operator may retry");
    assert.equal(cancelCalls(f).length, 1);
  });
}

test("baseline 100% with onboarding incomplete never fills the overall bar", async t => {
  const f = await mount(t);
  const bars = f.tree.root.findAllByProps({ role: "progressbar" });
  for (const bar of bars) assert.equal(bar.props["aria-valuenow"], undefined);
  const text = textOf(f.tree);
  assert.match(text, /Overall progress unavailable/);
  assert.match(text, /Baseline: 367 \/ 367 processed \(100%\)/);
  assert.match(text, /Overall cycle progress: unavailable/);
  assert.doesNotMatch(text, /Overall cycle progress: 100|Baseline progress/);
});

test("only a genuine authoritative overall percentage fills the bar", async t => {
  const f = await mount(t, { status: { status: "RUNNING", authoritative_progress: { ...baselineDone, overall_percentage: 42 } } });
  assert.ok(f.tree.root.findAllByProps({ role: "progressbar" }).some(b => b.props["aria-valuenow"] === 42));
  const bad = await mount(t, { status: { status: "RUNNING", authoritative_progress: { ...baselineDone, overall_percentage: 140 } } });
  for (const bar of bad.tree.root.findAllByProps({ role: "progressbar" })) assert.equal(bar.props["aria-valuenow"], undefined);
});

test("a terminal failure shows its code and is not presented as completion", async t => {
  const f = await mount(t, { status: { status: "FAILED", error_code: "ETF_REQUEST_BUDGET_EXHAUSTED", authoritative_progress: baselineDone } });
  const text = textOf(f.tree);
  assert.match(text, /ETF_REQUEST_BUDGET_EXHAUSTED/);
  assert.match(text, /technical\s+failure/);
  assert.equal(f.tree.root.findAllByProps({ role: "progressbar" }).some(b => b.props["aria-valuenow"] === 100), false);
});

test("null overall progress shows the text state and no animated bar that could read as a percentage", async t => {
  const f = await mount(t);
  const unavailable = f.tree.root.findAllByProps({ "data-testid": "overall-progress-unavailable" });
  assert.ok(unavailable.length > 0);
  assert.match(textOf(f.tree), /Overall progress unavailable/);
  const overallBars = f.tree.root.findAllByProps({ role: "progressbar" })
    .filter(b => /Overall cycle progress/.test(String(b.props["aria-label"] ?? "")));
  assert.equal(overallBars.length, 0);
});

test("an authoritative percentage replaces the unavailable text with a determinate bar", async t => {
  const f = await mount(t, { status: { status: "RUNNING", authoritative_progress: { ...baselineDone, overall_percentage: 42 } } });
  assert.equal(f.tree.root.findAllByProps({ "data-testid": "overall-progress-unavailable" }).length, 0);
  assert.ok(f.tree.root.findAllByProps({ role: "progressbar" }).some(b => b.props["aria-valuenow"] === 42));
});

test("history zero-success state keeps failed and skipped separate and never calls them onboarding successes", async t => {
  const phases = [
    { phase: "IDENTITY_VALIDATION", number: 2, observed: true, unit: "INSTRUMENTS", total: 367, succeeded: 359, failed: 0, skipped: 8, reused: 0, pending: 0, remaining: 0, in_progress: 0, attempted: 359, attempt_count: 359, failed_attempts: 0 },
    { phase: "HISTORY_ONBOARDING", number: 3, observed: true, unit: "INSTRUMENTS", total: 367, succeeded: 0, failed: 15, skipped: 12, reused: 0, pending: 340, remaining: 340, in_progress: 0, attempted: 15, attempt_count: 15, failed_attempts: 15 },
  ];
  const f = await mount(t, { status: { status: "RUNNING", authoritative_progress: baselineDone,
    etf_phase_progress: { overall_percentage: null, current_phase: "HISTORY_ONBOARDING", phases } } });
  const text = textOf(f.tree);
  assert.match(text, /Succeeded or reused means every expected session in a verified calendar is stored\..*Failed and skipped\s+instruments are not successfully onboarded/);
  assert.match(text, /first-pass processing/);
  assert.doesNotMatch(text, /onboarding (complete|succeeded)/i);
  assert.doesNotMatch(text, /partialNot recorded/); // legacy rows without a partial counter hide that label
});

test("a partial history count is shown on its own and never added to succeeded", async t => {
  const phases = [{ phase: "HISTORY_ONBOARDING", number: 3, observed: true, unit: "INSTRUMENTS", total: 10, succeeded: 2,
    partial: 3, failed: 1, skipped: 1, reused: 0, pending: 3, remaining: 3, in_progress: 0, attempted: 7, attempt_count: 7, failed_attempts: 1 }];
  const f = await mount(t, { status: { status: "RUNNING", authoritative_progress: baselineDone,
    etf_phase_progress: { overall_percentage: null, current_phase: "HISTORY_ONBOARDING", phases } } });
  const text = textOf(f.tree);
  assert.match(text, /succeeded2/);
  assert.match(text, /partial3/);
  assert.match(text, /Partial means\s+verified bars were stored but coverage is not certified complete/);
});
