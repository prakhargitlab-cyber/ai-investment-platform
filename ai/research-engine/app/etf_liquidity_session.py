"""Verification that an NSE trading-volume fact is COMPLETED-session evidence.

NSE market-watch ``totalTradedVolume`` is cumulative for the session in progress, so a value read while the
market is open is a lower bound, not a session total. Only a volume that is provably the final figure for its
exchange session may drive the 1,000-unit EXTREME_ILLIQUIDITY gate or the authoritative liquidity score.

Pure and deterministic: no provider request, no database access. The official schedule and calendar exceptions
(early close, special session, closure) are supplied by the caller; without them nothing can be proven and the
fact stays provisional (fail closed). Legacy facts that carry no session metadata are never reinterpreted as
completed-session evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo

from app.market_sessions import session_bounds

IST = ZoneInfo("Asia/Kolkata")
NSE_TIMESTAMP_FORMAT = "%d-%b-%Y %H:%M:%S"
SESSION_TIMESTAMP_BASIS = "NSE_MARKET_SESSION_IST"


class VolumeSessionState(StrEnum):
    COMPLETE = "COMPLETE"        # verified final volume of a completed exchange session
    PROVISIONAL = "PROVISIONAL"  # session in progress, or completion cannot be proven
    CONFLICT = "CONFLICT"        # metadata contradicts itself, the fact date or the official calendar


@dataclass(frozen=True)
class VolumeSessionAssessment:
    state: VolumeSessionState
    reason: str
    session_date: str | None = None
    source_timestamp: str | None = None
    market_status: str | None = None
    session_close_utc: str | None = None

    @property
    def verified(self) -> bool:
        return self.state is VolumeSessionState.COMPLETE

    def to_dict(self) -> dict:
        return {"state": self.state.value, "reason": self.reason, "session_date": self.session_date,
                "source_timestamp": self.source_timestamp, "market_status": self.market_status,
                "session_close_utc": self.session_close_utc}


def _result(state, reason, **kw) -> VolumeSessionAssessment:
    return VolumeSessionAssessment(state, reason, **kw)


def _as_utc(value) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def assess_volume_session(fact, calendar=None, *, market: str = "NSE") -> VolumeSessionAssessment:
    """Classify ``fact`` (an EtfFact for TRADING_VOLUME). ``calendar`` is ``(schedules, exceptions)`` or None."""
    provenance = getattr(fact, "provenance", None)
    metadata = getattr(provenance, "source_metadata", None)
    session = metadata.get("session") if isinstance(metadata, dict) else None
    if not isinstance(session, dict) or metadata.get("timestamp_basis") != SESSION_TIMESTAMP_BASIS:
        return _result(VolumeSessionState.PROVISIONAL, "SESSION_METADATA_MISSING")
    raw_stamp, status = session.get("timestamp"), session.get("marketStatus")
    # NSE nests the state: envelope["marketStatus"] == {"market": "CM", "marketStatus": "Closed", ...}
    status = status.get("marketStatus") if isinstance(status, dict) else None
    shown = dict(source_timestamp=raw_stamp if isinstance(raw_stamp, str) else None,
                 market_status=status if isinstance(status, str) else None)
    if not isinstance(raw_stamp, str) or not isinstance(status, str):
        return _result(VolumeSessionState.PROVISIONAL, "SESSION_METADATA_INCOMPLETE", **shown)
    try:
        stamp = datetime.strptime(raw_stamp, NSE_TIMESTAMP_FORMAT).replace(tzinfo=IST)
    except ValueError:
        return _result(VolumeSessionState.PROVISIONAL, "SESSION_TIMESTAMP_UNPARSEABLE", **shown)
    as_of = getattr(fact, "as_of_date", None)
    if as_of is None or stamp.date() != as_of:
        return _result(VolumeSessionState.CONFLICT, "SESSION_DATE_CONFLICT", **shown)
    shown["session_date"] = as_of.isoformat()
    if not calendar:
        return _result(VolumeSessionState.PROVISIONAL, "TRADING_CALENDAR_UNAVAILABLE", **shown)
    schedules, exceptions = calendar
    try:
        bounds = session_bounds(market, list(schedules), list(exceptions), as_of)
    except Exception:  # a malformed calendar must never prove completion
        bounds = None
    if bounds is None:
        return _result(VolumeSessionState.CONFLICT, "NO_OFFICIAL_SESSION_ON_DATE", **shown)
    close = bounds[1]
    shown["session_close_utc"] = close.isoformat()
    normalized = status.strip().upper()
    if normalized != "CLOSED":
        return _result(VolumeSessionState.PROVISIONAL, "MARKET_NOT_CLOSED", **shown)
    if stamp.astimezone(timezone.utc) < close:
        return _result(VolumeSessionState.PROVISIONAL, "SOURCE_TIMESTAMP_BEFORE_SESSION_CLOSE", **shown)
    retrieved = _as_utc(getattr(provenance, "retrieved_at", None))
    if retrieved is not None and retrieved < close:
        return _result(VolumeSessionState.CONFLICT, "RETRIEVED_BEFORE_SESSION_CLOSE", **shown)
    return _result(VolumeSessionState.COMPLETE, "COMPLETED_SESSION_VERIFIED", **shown)
