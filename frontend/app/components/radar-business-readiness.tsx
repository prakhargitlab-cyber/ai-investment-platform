"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { request } from "../lib/portfolio-api";
import { ETF_INITIALIZE_PATH, RADAR_READINESS_PATH, parseRadarReadiness,
  type RadarKind, type RadarReadinessReport } from "../lib/radar-readiness";

export function useRadarBusinessReadiness(kind: RadarKind) {
  const [report, setReport] = useState<RadarReadinessReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const retry = useCallback(() => {
    setLoading(true);
    setFailed(false);
    setRevision(value => value + 1);
  }, []);
  useEffect(() => {
    let active = true;
    request<unknown>(RADAR_READINESS_PATH).then(parseRadarReadiness).then(value => {
      if (active) { setReport(value); setLoading(false); setFailed(false); }
    }).catch(() => {
      if (active) { setReport(null); setLoading(false); setFailed(true); }
    });
    return () => { active = false; };
  }, [revision]);
  const readiness = report?.radars[kind] ?? null;
  return { report, readiness, loading, failed, retry,
    canSubmit: !loading && !failed && readiness?.status === "READY" && readiness.can_submit === true };
}

const INITIALIZATION_CODES = new Set(["ETF_INITIALIZATION_REQUIRED", "ETF_INITIALIZATION_FAILED",
  "ETF_INITIALIZATION_INTERRUPTED", "ETF_INITIALIZATION_IN_PROGRESS", "ETF_CANONICAL_UNIVERSE_EMPTY",
  "ETF_CANONICAL_IDENTITY_INVALID", "ETF_CANONICAL_SNAPSHOT_MISMATCH", "ETF_OFFICIAL_SOURCE_UNAVAILABLE",
  "ETF_SECURITY_MASTER_UNAVAILABLE", "ETF_OFFICIAL_IDENTITY_INVALID", "ETF_OFFICIAL_IDENTITY_CONFLICT"]);

export function RadarBusinessReadinessPanel({ kind, roles, state, initializationBlocked = false }: {
  kind: RadarKind;
  roles: string[];
  state: ReturnType<typeof useRadarBusinessReadiness>;
  initializationBlocked?: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const [initializing, setInitializing] = useState(false);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const initializationPending = useRef(false);
  const label = kind === "ETF" ? "ETF" : "Equity";
  const readinessLabel = kind === "ETF"
    ? "Current ETF canonical initialization and run readiness"
    : `${label} run readiness`;
  const canInitialize = kind === "ETF" && roles.includes("ADMIN") && !state.loading && !state.failed
    && !initializationBlocked && state.readiness !== null && state.readiness.status !== "READY"
    && !state.readiness.active_cycle_id && state.readiness.codes.some(item => INITIALIZATION_CODES.has(item.code));
  const initialize = async () => {
    if (!canInitialize || !confirming || initializing || initializationPending.current) return;
    initializationPending.current = true;
    setInitializing(true);
    setActionMessage(null);
    try {
      await request<unknown>(ETF_INITIALIZE_PATH, { method: "POST" });
      setActionMessage("Initialization request returned. Review the refreshed readiness diagnostics.");
    } catch (failure) {
      const status = (failure as { status?: number }).status;
      setActionMessage(status === 401 ? "Sign in again to initialize ETF reference data."
        : status === 403 ? "Administrator access is required to initialize ETF reference data."
        : status === 409 ? "ETF initialization is already running. Refresh readiness before retrying."
        : "ETF initialization could not be completed. Review readiness diagnostics before retrying.");
    } finally {
      initializationPending.current = false;
      setInitializing(false);
      setConfirming(false);
      state.retry();
    }
  };
  return <div className="broker-note radar-business-readiness" aria-label={readinessLabel}>
    <p role="status" aria-live="polite"><strong>{readinessLabel}: </strong>
      {state.loading ? "Checking initialization…" : state.failed ? "Unavailable"
        : state.readiness?.status.toLowerCase() ?? "Unavailable"}
    </p>
    {kind === "ETF" ? <p>This current check covers canonical reference identities and whether a research cycle can start.
      Research evidence and entry readiness are recorded separately with the published results.</p> : null}
    {state.failed ? <p role="alert">Readiness could not be verified. Run remains disabled. <code>RADAR_READINESS_UNAVAILABLE</code></p> : null}
    {!state.loading && state.readiness ? <>
      <p>{state.readiness.canonical_count === null ? "Canonical count unavailable."
        : `${state.readiness.canonical_count.toLocaleString()} canonical instruments reported.`}
        {state.report ? ` Checked ${new Date(state.report.checked_at).toLocaleString()}.` : ""}</p>
      {state.readiness.codes.length ? <ul>{state.readiness.codes.map((item, index) =>
        <li key={`${item.code}-${index}`}><code>{item.code}</code>: {item.message}</li>)}</ul> : null}
    </> : null}
    <div className="radar-readiness-actions">
      <button type="button" className="button button-secondary" disabled={state.loading || initializing}
        onClick={state.retry}>Retry readiness</button>
      {canInitialize && !confirming ? <button type="button" className="button button-secondary"
        disabled={initializing} onClick={() => { setConfirming(true); setActionMessage(null); }}>
        Initialize / retry ETF reference data</button> : null}
    </div>
    {confirming && canInitialize ? <div role="group" aria-label="Confirm ETF reference initialization">
      <p>This updates canonical ETF reference identities from official sources. It does not start research.</p>
      <button type="button" className="button button-secondary" disabled={initializing}
        onClick={() => void initialize()}>{initializing ? "Initializing ETF reference data…" : "Confirm ETF initialization"}</button>
      <button type="button" className="button button-secondary" disabled={initializing}
        onClick={() => setConfirming(false)}>Cancel initialization</button>
    </div> : null}
    {actionMessage ? <p role="status">{actionMessage}</p> : null}
  </div>;
}
