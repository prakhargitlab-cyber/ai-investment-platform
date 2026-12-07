// Synthetic counters only: no live cycle, provider or network request.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { React, renderToStaticMarkup, loadEtfModule } from "./etf-test-helpers.mjs";

const { EtfPhaseProcessingBar, phaseProcessingProgress } = loadEtfModule("components/etf-radar");

function row(o = {}) {
  const r = { phase: "HISTORY_ONBOARDING", observed: true, total: 367, succeeded: 0, partial: 0, failed: 0,
    skipped: 0, reused: 0, in_progress: 0, ...o };
  const recorded = r.succeeded + r.partial + r.failed + r.skipped + r.reused;
  r.remaining ??= r.total - recorded;
  r.pending ??= r.remaining - r.in_progress;
  return r;
}
const progress = (r, phase = "HISTORY_ONBOARDING") => ({ current_phase: phase, overall_percentage: null, phases: [r] });
const html = (p, status = "RUNNING") => renderToStaticMarkup(React.createElement(EtfPhaseProcessingBar, { progress: p, status }));
const text = h => h.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

test("captured history counters: 93 of 367 recorded (25.3%), outcomes shown separately", () => {
  const p = progress(row({ succeeded: 27, partial: 44, failed: 16, skipped: 6, in_progress: 1 }));
  const r = phaseProcessingProgress(p);
  assert.equal(r.ok, true);
  assert.equal(r.recorded, 93); assert.equal(r.percent, 25.3);
  assert.equal(r.counts.remaining, 274);
  const t = text(html(p));
  assert.match(t, /Historical onboarding - 93 of 367 outcomes recorded \(25\.3%\)/);
  assert.match(t, /Phase processing progress/);
  for (const [label, value] of [["Succeeded", 27], ["Partial", 44], ["Failed", 16], ["Skipped", 6], ["In progress", 1], ["Remaining", 274]])
    assert.match(t, new RegExp(`${label} ${value}\\b`));
  assert.match(html(p), /role="progressbar"[^>]*aria-valuenow="25\.3"/);
  assert.match(html(p), /style="width:25\.3%"/);
});

test("0/367 and 367/367 are shown exactly; completion of one phase is not overall completion", () => {
  assert.match(text(html(progress(row()))), /0 of 367 outcomes recorded \(0\.0%\)/);
  const done = progress(row({ succeeded: 300, partial: 20, failed: 30, skipped: 10, reused: 7 }), "IDENTITY_VALIDATION");
  done.phases[0].phase = "IDENTITY_VALIDATION";
  const h = html(done, "RUNNING");
  assert.match(text(h), /Identity validation - 367 of 367 outcomes recorded \(100\.0%\)/);
  assert.match(text(h), /not overall cycle progress/);
  assert.doesNotMatch(h, /Overall progress/);
});

test("partial is excluded from succeeded, in-progress and retries are not recorded outcomes", () => {
  const r = phaseProcessingProgress(progress(row({ succeeded: 1, partial: 5, in_progress: 3 })));
  assert.equal(r.counts.succeeded, 1); assert.equal(r.counts.partial, 5);
  assert.equal(r.recorded, 6); assert.equal(r.counts.in_progress, 3);
  const withAttempts = progress({ ...row({ succeeded: 2 }), attempt_count: 40, failed_attempts: 30, attempted: 2 });
  assert.equal(phaseProcessingProgress(withAttempts).recorded, 2);
});

test("missing, malformed, legacy and contradictory counters fail closed to 'Phase progress unavailable'", () => {
  const bad = [
    row({ succeeded: 5 }), // baseline for mutation below
  ];
  const cases = {
    "missing partial (legacy row)": (() => { const r = row({ succeeded: 5 }); delete r.partial; return r; })(),
    "null total": { ...row(), total: null },
    "zero total": { ...row(), total: 0, remaining: 0, pending: 0 },
    "string count": { ...row({ succeeded: 5 }), succeeded: "5" },
    "fractional count": { ...row(), failed: 1.5 },
    "negative count": { ...row(), skipped: -1 },
    "recorded exceeds total": { ...row({ succeeded: 400 }), remaining: 0, pending: 0 },
    "remaining contradicts total": { ...row({ succeeded: 5 }), remaining: 999 },
    "pending + in-progress contradict remaining": { ...row({ succeeded: 5, in_progress: 2 }), pending: 500 },
    "unobserved phase": { ...row(), observed: false },
  };
  assert.equal(bad.length, 1);
  for (const [name, r] of Object.entries(cases)) {
    assert.equal(phaseProcessingProgress(progress(r)).ok, false, name);
    const t = text(html(progress(r)));
    assert.match(t, /Phase progress unavailable/, name);
    assert.doesNotMatch(html(progress(r)), /role="progressbar"/, name);
    assert.doesNotMatch(t, /\d+(\.\d)?%/, name);
  }
  for (const p of [null, undefined, {}, { current_phase: null, phases: [] }, { current_phase: "HISTORY_ONBOARDING" },
                   { current_phase: "HISTORY_ONBOARDING", phases: [] }])
    assert.equal(phaseProcessingProgress(p).ok, false);
});

test("terminal FAILED and CANCELLED cycles keep final counters, static bar, no animation class", () => {
  const p = progress(row({ succeeded: 27, partial: 44, failed: 16, skipped: 6 }));
  for (const status of ["FAILED", "CANCELLED"]) {
    const h = html(p, status);
    assert.match(text(h), /93 of 367 outcomes recorded \(25\.3%\)/);
    assert.match(text(h), new RegExp(`Final counters of a ${status.toLowerCase()} cycle`));
    assert.doesNotMatch(h, /bar-track-indeterminate/);
  }
});

test("overall progress stays unavailable: the ETF panel still passes null and the bar never claims overall", () => {
  const src = fs.readFileSync(new URL("../app/components/etf-radar.tsx", import.meta.url), "utf8");
  assert.match(src, /unavailableLabel="Overall progress unavailable"/);
  assert.match(src, /<EtfPhaseProcessingBar progress=\{activeCycle\.phaseProgress\}/);
  assert.match(text(html(progress(row({ succeeded: 367 })))), /not overall cycle progress/);
});

test("Equity Radar does not use the ETF phase bar or any phase counters", () => {
  for (const file of ["opportunity-radar.tsx"]) {
    const src = fs.readFileSync(new URL(`../app/components/${file}`, import.meta.url), "utf8");
    assert.doesNotMatch(src, /EtfPhaseProcessingBar|phaseProcessingProgress|etf_phase_progress/);
  }
});
