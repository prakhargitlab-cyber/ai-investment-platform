"use client";

import { useState, type ReactNode } from "react";
import {
  candidateId,
  completedLiquidity,
  humanize,
  metricDisplay,
  researchStatusLabel,
  type EtfCandidate,
  type EtfCycleResult,
} from "../lib/etf-radar-model";
import {
  buildShortlists,
  buyBlockers,
  DOCUMENTED_EXIT_RULES,
  predatesPolicy,
  SHORTLIST_LIMIT,
  sortShortlist,
  verifiedEntryPrice,
  watchKind,
  type EtfExitRule,
  type ShortlistSort,
  type WatchKind,
} from "../lib/etf-shortlists";
import { Badge, type Tone } from "./ui";

const KINDS: Record<WatchKind, [string, Tone, string]> = {
  UNVERIFIED_OPPORTUNITY: [
    "Unverified opportunity",
    "info",
    "Scored as an opportunity, but not verified for entry",
  ],
  WATCH: ["Watch", "neutral", "Mid-range research score worth monitoring"],
  HELD: [
    "Held for liquidity evidence",
    "warning",
    "Classification withheld until completed-session volume is verified",
  ],
  RISK_FLAGGED: [
    "Risk-flagged",
    "negative",
    "Weak research classification; this is not a sell signal",
  ],
};
const SORTS: [ShortlistSort, string][] = [
  ["priority", "Priority"],
  ["score", "Score"],
  ["confidence", "Confidence"],
  ["symbol", "Symbol"],
];

function liquidityText(c: EtfCandidate): string {
  const volume = metricDisplay(c, "trading_volume");
  const session = c.liquidity_evidence?.volume_session;
  if (completedLiquidity(c)) return `${volume} (completed session)`;
  if (!session) return `${volume} (session not recorded)`;
  return `${volume} (${session.state === "CONFLICT" ? "conflicting" : "provisional"}, excluded)`;
}
const freshnessText = (c: EtfCandidate) => {
  const session = c.liquidity_evidence?.volume_session;
  return session?.session_date
    ? `Market session ${session.session_date}`
    : "Market session not recorded";
};
const riskText = (c: EtfCandidate) =>
  !c.analysis_recorded
    ? "Not recorded"
    : c.risk_gates
        .filter((g) => g.triggered)
        .map((g) => humanize(g.gate_id).toLowerCase())
        .join(", ") || "No gates triggered";
/** The liquidity hold explains the classification, so it is never cut off the end of a long list. */
const HOLD = "LIQUIDITY_EVIDENCE_UNVERIFIED";
function missingText(missing: string[] = []): string {
  const ordered = [
    ...missing.filter((v) => v === HOLD),
    ...missing.filter((v) => v !== HOLD),
  ];
  const shown = ordered.slice(0, 4).map((v) => humanize(v).toLowerCase());
  return shown.length
    ? shown.join(", ") +
        (ordered.length > 4 ? ` and ${ordered.length - 4} more` : "")
    : "None recorded";
}
const signalText = (values: string[] | undefined) =>
  values?.map((v) => humanize(v).toLowerCase()).join(", ");

function Fact({
  label,
  wide,
  children,
}: {
  label: string;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={wide ? "etf-shortlist-wide" : undefined}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Shortlist({
  id,
  title,
  description,
  empty,
  rows,
  sorts,
  onAnalyze,
  badge,
  facts,
}: {
  id: "buy" | "sell" | "watch";
  title: string;
  description: string;
  empty: string;
  rows: EtfCandidate[];
  sorts: ShortlistSort[];
  onAnalyze: (item: EtfCandidate) => void;
  badge?: (c: EtfCandidate) => ReactNode;
  facts: (c: EtfCandidate) => ReactNode;
}) {
  const [sort, setSort] = useState<ShortlistSort>(sorts[0]);
  const [limit, setLimit] = useState(SHORTLIST_LIMIT);
  const visible = sortShortlist(rows, sort).slice(0, limit);
  return (
    <section
      className={`etf-shortlist etf-shortlist-${id}`}
      aria-labelledby={`etf-shortlist-${id}`}
    >
      <div className="etf-shortlist-heading">
        <h4 id={`etf-shortlist-${id}`}>
          {title} ({rows.length})
        </h4>
        {rows.length > 1 ? (
          <label>
            Sort by
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as ShortlistSort)}
            >
              {SORTS.filter(([key]) => sorts.includes(key)).map(
                ([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ),
              )}
            </select>
          </label>
        ) : null}
      </div>
      <p>{description}</p>
      {rows.length ? (
        <ol className="etf-shortlist-cards">
          {visible.map((c) => (
            <li key={candidateId(c)}>
              <div className="etf-shortlist-heading">
                <button
                  type="button"
                  className="etf-symbol-button"
                  aria-label={`Open analysis for ${c.symbol ?? "ETF"}`}
                  onClick={() => onAnalyze(c)}
                >
                  {c.symbol ?? "Unknown ETF"}
                </button>
                {badge?.(c)}
              </div>
              <p>
                {c.fund_name ?? c.canonical_name ?? "Fund name unavailable"}
              </p>
              <dl>
                <Fact label="Research score">
                  {c.rule_engine_result?.overall_score?.toFixed(1) ??
                    "Unavailable"}
                </Fact>
                <Fact label="Confidence">
                  {c.rule_engine_result?.confidence ?? "Unavailable"}
                </Fact>
                <Fact label="Liquidity">{liquidityText(c)}</Fact>
                <Fact label="Risk">{riskText(c)}</Fact>
                {facts(c)}
                <Fact label="Evidence freshness" wide>
                  {freshnessText(c)}
                </Fact>
              </dl>
            </li>
          ))}
        </ol>
      ) : (
        <p role="status">{empty}</p>
      )}
      {rows.length > SHORTLIST_LIMIT ? (
        <div className="etf-shortlist-heading">
          <span>
            Showing {visible.length} of {rows.length}
          </span>
          {visible.length < rows.length ? (
            <button
              type="button"
              className="button button-secondary"
              onClick={() => setLimit(limit + SHORTLIST_LIMIT)}
            >
              View more
            </button>
          ) : (
            <button
              type="button"
              className="button button-secondary"
              onClick={() => setLimit(SHORTLIST_LIMIT)}
            >
              Show fewer
            </button>
          )}
        </div>
      ) : null}
    </section>
  );
}

/** Three separate views over one persisted cycle. Actionable lists stay empty unless every criterion is verified. */
export function EtfShortlists({
  data,
  onAnalyze,
  now: clock,
  exitRules = DOCUMENTED_EXIT_RULES,
  verifiedHoldingIds,
}: {
  data: EtfCycleResult;
  onAnalyze: (item: EtfCandidate) => void;
  now?: number;
  exitRules?: readonly EtfExitRule[];
  verifiedHoldingIds?: ReadonlySet<string>;
}) {
  const [loadedAt] = useState(() => Date.now());
  const context = { now: clock ?? loadedAt, exitRules, verifiedHoldingIds };
  const { buy, sell, watch } = buildShortlists(data, context);
  const historical = predatesPolicy(data);
  const sessions = { COMPLETE: 0, PROVISIONAL: 0, CONFLICT: 0, none: 0 };
  for (const c of data.candidates)
    sessions[c.liquidity_evidence?.volume_session?.state ?? "none"]++;
  const evaluated = (
    <time dateTime={data.as_of}>{new Date(data.as_of).toLocaleString()}</time>
  );
  return (
    <section
      className="etf-shortlists"
      aria-label="ETF shortlists"
      key={data.cycle_id}
    >
      <h3>ETF shortlists</h3>
      <dl className="etf-shortlist-meta">
        <div>
          <dt>Cycle</dt>
          <dd>
            <code>{data.cycle_id}</code>
          </dd>
        </div>
        <div>
          <dt>Evaluated</dt>
          <dd>{evaluated}</dd>
        </div>
        <div>
          <dt>Policy</dt>
          <dd>{data.policy_version ?? "Not recorded (before P2)"}</dd>
        </div>
        <div>
          <dt>Volume evidence</dt>
          <dd>
            {sessions.COMPLETE} completed, {sessions.PROVISIONAL} provisional,{" "}
            {sessions.CONFLICT} conflicting, {sessions.none} not recorded
          </dd>
        </div>
      </dl>
      {historical ? (
        <p className="etf-evidence-notice" role="note">
          Historical cycle: it was not evaluated under the current P2 liquidity
          policy, so it cannot supply verified Buy or Sell candidates.
        </p>
      ) : null}
      <Shortlist
        onAnalyze={onAnalyze}
        id="buy"
        title="Best to Buy"
        description="ETFs meeting every verified entry criterion."
        empty="No ETFs currently meet the verified Best to Buy criteria."
        rows={buy}
        sorts={["score", "confidence", "symbol"]}
        facts={(c) => (
          <>
            <Fact label="Verified entry price">
              {verifiedEntryPrice(c) ?? "Not available"}
            </Fact>
            <Fact label="Evaluated">{evaluated}</Fact>
            <Fact label="Reasons" wide>
              {signalText(c.positive_signals) ||
                c.actionable_recommendation?.explanation ||
                "Not recorded"}
            </Fact>
          </>
        )}
      />
      <Shortlist
        onAnalyze={onAnalyze}
        id="sell"
        title="Best to Sell"
        description="ETFs with a verified exit signal. An Avoid classification alone does not qualify."
        empty="No ETFs currently meet the verified Best to Sell criteria."
        rows={sell}
        sorts={["score", "confidence", "symbol"]}
        facts={(c) => (
          <>
            <Fact label="Exit signal">
              {c.exit_signal
                ? `${humanize(c.exit_signal.rule_id)} (${c.exit_signal.rule_version})`
                : "Not recorded"}
            </Fact>
            <Fact label="Evidence status">
              {c.exit_signal?.evidence_status ?? "Not recorded"}
              {c.exit_signal?.evidence_date
                ? `, ${c.exit_signal.evidence_date}`
                : ""}
            </Fact>
            <Fact label="Rationale" wide>
              {c.exit_signal?.rationale ?? "Not recorded"}
            </Fact>
          </>
        )}
      />
      <Shortlist
        onAnalyze={onAnalyze}
        id="watch"
        title="Preliminary Research Watchlist"
        description="For further research only. These are not trade recommendations."
        empty="No ETFs in this cycle are flagged for preliminary research."
        rows={watch}
        sorts={["priority", "score", "confidence", "symbol"]}
        badge={(c) => {
          const kind = watchKind(c);
          return kind ? (
            <Badge tone={KINDS[kind][1]}>{KINDS[kind][0]}</Badge>
          ) : null;
        }}
        facts={(c) => {
          const kind = watchKind(c);
          return (
            <>
              <Fact label="Status" wide>
                {researchStatusLabel(c)}
              </Fact>
              <Fact label="Why investigate" wide>
                {kind ? KINDS[kind][2] : "Not recorded"}
              </Fact>
              <Fact label="Unmet buy criteria" wide>
                {buyBlockers(c, data, context).slice(0, 3).join("; ") ||
                  "None recorded"}
              </Fact>
              <Fact label="Missing evidence" wide>
                {missingText(c.missing_data)}
              </Fact>
            </>
          );
        }}
      />
    </section>
  );
}
