/** Deterministic ETF shortlists over one persisted cycle. Presentation only: no scoring, acquisition or inferred evidence. */
import {
  candidateId,
  completedLiquidity,
  completeFundEvidence,
  entrySessionVerified,
  ETF_POLICY_VERSION,
  finite,
  metricRaw,
  sortEtfs,
  verifiedEntry,
  type EtfCandidate,
  type EtfCycleResult,
} from "./etf-radar-model";

export const SHORTLIST_LIMIT = 5;
const FAVORABLE = ["OPPORTUNITY", "STRONG_OPPORTUNITY"];
const DAY = 86_400_000;

export type EtfExitRule = {
  rule_id: string;
  rule_version: string;
  /** POSITION rules apply only to a fund the viewer verifiably holds. */
  scope: "POSITION" | "MARKET";
  documentation: string;
};
/**
 * Documented deterministic ETF exit rules. Deliberately empty: no ETF exit policy has been approved, so Best to Sell
 * cannot be populated. AVOID is a research classification and is never read as an exit rule.
 */
export const DOCUMENTED_EXIT_RULES: readonly EtfExitRule[] = [];

export type ShortlistContext = {
  now: number;
  exitRules?: readonly EtfExitRule[];
  /** Canonical instrument ids of holdings verified for this viewer. Absent means none are known. */
  verifiedHoldingIds?: ReadonlySet<string>;
};

export const predatesPolicy = (cycle: EtfCycleResult): boolean =>
  cycle.policy_version !== ETF_POLICY_VERSION;

/** Same one-day window the backend applies to price, volume, spread and NAV (ETF_MAX_AGE). */
export function marketEvidenceCurrent(
  date: string | null | undefined,
  now: number,
): boolean {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return false;
  const at = Date.parse(`${date}T00:00:00Z`);
  if (!Number.isFinite(at)) return false;
  const age = Math.floor(now / DAY) - at / DAY;
  return age >= 0 && age <= 1;
}

const identified = (c: EtfCandidate) =>
  c.disposition === "EVALUATED" &&
  !!c.global_instrument_id &&
  !!c.symbol &&
  c.analysis_recorded === true &&
  !c.contract_issues?.length;

/** Every unmet Best to Buy criterion, in a fixed order. An empty list is the only way to qualify. */
export function buyBlockers(
  c: EtfCandidate,
  cycle: EtfCycleResult,
  { now }: ShortlistContext,
): string[] {
  const checks: [boolean, string][] = [
    [!predatesPolicy(cycle), "Cycle predates the P2 liquidity policy"],
    [
      FAVORABLE.includes(c.recommendation ?? ""),
      "Not classified as an opportunity",
    ],
    [identified(c), "Identity or analysis record is not verified"],
    [
      !!c.peer_group && c.peer_group !== "UNCLASSIFIED",
      "Peer group is not verified",
    ],
    [
      completedLiquidity(c),
      "Completed-session liquidity is not verified",
    ],
    [
      marketEvidenceCurrent(
        c.liquidity_evidence?.volume_session?.session_date,
        now,
      ),
      "Market evidence is not current",
    ],
    [metricRaw(c, "bid_ask_spread") != null, "Bid/ask spread is missing"],
    [
      entrySessionVerified(c) && c.entry_inputs?.premium_percent != null,
      "NAV and market price are not verified for the same session",
    ],
    [completeFundEvidence(c), "Core fund evidence is incomplete"],
    [
      !c.risk_gates.some((g) => g.triggered && g.severity === "BLOCKING"),
      "A blocking risk gate is triggered",
    ],
    [
      finite(c.rule_engine_result?.overall_score) != null,
      "No research score was recorded",
    ],
    [verifiedEntry(c), "Entry conditions are not verified as favorable"],
  ];
  return checks.filter(([met]) => !met).map(([, reason]) => reason);
}

/** A verified exit signal needs a documented rule, verified current evidence and, for position rules, a verified holding. */
export function sellEligible(
  c: EtfCandidate,
  cycle: EtfCycleResult,
  {
    now,
    exitRules = DOCUMENTED_EXIT_RULES,
    verifiedHoldingIds,
  }: ShortlistContext,
): boolean {
  const signal = c.exit_signal;
  const rule = exitRules.find(
    (r) =>
      r.rule_id === signal?.rule_id && r.rule_version === signal.rule_version,
  );
  return (
    !!signal &&
    !!rule &&
    !predatesPolicy(cycle) &&
    identified(c) &&
    signal.triggered &&
    signal.evidence_status === "VERIFIED" &&
    !!signal.rationale &&
    marketEvidenceCurrent(signal.evidence_date, now) &&
    (rule.scope === "MARKET" ||
      verifiedHoldingIds?.has(c.global_instrument_id ?? "") === true)
  );
}

export type WatchKind =
  | "UNVERIFIED_OPPORTUNITY"
  | "WATCH"
  | "HELD"
  | "RISK_FLAGGED";
const WATCH_ORDER: WatchKind[] = [
  "UNVERIFIED_OPPORTUNITY",
  "WATCH",
  "HELD",
  "RISK_FLAGGED",
];
/** Why an evaluated ETF deserves research, or null. Plain insufficient data is not a lead. */
export function watchKind(c: EtfCandidate): WatchKind | null {
  if (c.disposition !== "EVALUATED") return null;
  if (FAVORABLE.includes(c.recommendation ?? ""))
    return "UNVERIFIED_OPPORTUNITY";
  if (c.recommendation === "WATCH") return "WATCH";
  if (c.recommendation === "AVOID") return "RISK_FLAGGED";
  return c.recommendation === "INSUFFICIENT_DATA" &&
    c.liquidity_evidence?.hold_reason
    ? "HELD"
    : null;
}

export type ShortlistSort = "priority" | "score" | "confidence" | "symbol";
/** Total order: every sort ends in score, then canonical id, so equal inputs always render identically. */
export function sortShortlist(
  rows: EtfCandidate[],
  sort: ShortlistSort,
): EtfCandidate[] {
  const byScore = sortEtfs(rows, "score", "desc");
  if (sort === "score") return byScore;
  const key = (c: EtfCandidate): string | number =>
    sort === "symbol"
      ? (c.symbol ?? "￿")
      : sort === "confidence"
        ? ({ HIGH: 0, MEDIUM: 1, LOW: 2 }[
            c.rule_engine_result?.confidence ?? ""
          ] ?? 3)
        : WATCH_ORDER.indexOf(watchKind(c) ?? "RISK_FLAGGED");
  return byScore.sort((a, b) => {
    const x = key(a),
      y = key(b);
    return x < y ? -1 : x > y ? 1 : 0;
  });
}

export function buildShortlists(
  cycle: EtfCycleResult,
  context: ShortlistContext,
) {
  const sell = cycle.candidates.filter((c) => sellEligible(c, cycle, context));
  const selling = new Set(sell.map(candidateId));
  // Contradictory signals are never both shown as actionable: an exit signal removes a buy.
  const buy = cycle.candidates.filter(
    (c) =>
      !selling.has(candidateId(c)) &&
      buyBlockers(c, cycle, context).length === 0,
  );
  const taken = new Set([...selling, ...buy.map(candidateId)]);
  const watch = cycle.candidates.filter(
    (c) => !taken.has(candidateId(c)) && watchKind(c) !== null,
  );
  return { buy, sell, watch };
}

/** The observed market price, only when it belongs to the verified session. Never a target. */
export function verifiedEntryPrice(c: EtfCandidate): string | null {
  const session = c.liquidity_evidence?.volume_session?.session_date;
  const ref = c.source_references?.find((r) => r.metric === "MARKET_PRICE");
  return entrySessionVerified(c) &&
    session &&
    ref?.as_of === session &&
    Number(ref.value) > 0
    ? ref.value
    : null;
}
