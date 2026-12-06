/** Business initialization state only; never a research recommendation or an execution grant. */
export type RadarKind = "EQUITY" | "ETF";
export type RadarBusinessStatus = "INITIALIZING" | "READY" | "BLOCKED" | "FAILED";
export type RadarBusinessReadiness = {
  status: RadarBusinessStatus;
  can_submit: boolean;
  codes: { code: string; message: string; retryable: boolean }[];
  canonical_count: number | null;
  active_cycle_id?: string | null;
};
export type RadarReadinessReport = {
  status: RadarBusinessStatus;
  checked_at: string;
  radars: Record<RadarKind, RadarBusinessReadiness>;
};
export const RADAR_READINESS_PATH = "/api/v1/research/radars/readiness";
export const ETF_INITIALIZE_PATH = "/api/v1/market-universe/india/nse-etf/initialize";
const statuses = new Set(["INITIALIZING", "READY", "BLOCKED", "FAILED"]);
const object = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
function invalid(): never {
  throw new Error("RADAR_READINESS_RESPONSE_INVALID");
}
export function parseRadarReadiness(value: unknown): RadarReadinessReport {
  if (!object(value) || !statuses.has(String(value.status)) || !object(value.radars)
      || typeof value.checked_at !== "string"
      || !/(?:Z|[+-]\d\d:\d\d)$/.test(value.checked_at)
      || !Number.isFinite(Date.parse(value.checked_at))) invalid();
  const radars = {} as Record<RadarKind, RadarBusinessReadiness>;
  for (const kind of ["EQUITY", "ETF"] as const) {
    const row = value.radars[kind];
    if (!object(row) || !statuses.has(String(row.status)) || typeof row.can_submit !== "boolean"
        || !(row.canonical_count === null || Number.isSafeInteger(row.canonical_count) && Number(row.canonical_count) >= 0)
        || !Array.isArray(row.codes) || row.codes.length > 64) invalid();
    if (row.active_cycle_id !== undefined && row.active_cycle_id !== null
        && (typeof row.active_cycle_id !== "string" || !row.active_cycle_id || row.active_cycle_id.length > 128)) invalid();
    if (row.status === "READY" && (row.can_submit !== true || !Number.isSafeInteger(row.canonical_count)
        || Number(row.canonical_count) <= 0 || row.codes.length !== 0 || row.active_cycle_id != null)) invalid();
    const codes = row.codes.map((item: unknown) => {
      if (!object(item) || typeof item.code !== "string" || !/^[A-Z][A-Z0-9_]{0,95}$/.test(item.code)
          || typeof item.message !== "string" || item.message.length > 300
          || typeof item.retryable !== "boolean") invalid();
      return { code: item.code, message: item.message, retryable: item.retryable };
    });
    radars[kind] = { status: row.status as RadarBusinessStatus, can_submit: row.can_submit,
      canonical_count: row.canonical_count as number | null, codes,
      active_cycle_id: typeof row.active_cycle_id === "string" && row.active_cycle_id ? row.active_cycle_id : null };
  }
  return { status: value.status as RadarBusinessStatus, checked_at: value.checked_at, radars };
}
