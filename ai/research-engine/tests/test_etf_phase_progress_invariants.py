"""Progress counters: terminal outcomes are exclusive and bounded; overall percentage is never invented."""
import pytest
from types import SimpleNamespace

from app.etf_phase_progress import PHASES, etf_phase_progress, record_etf_phase


class Checkpoint:
    async def save_selection(self, selection):
        self.saved = selection


async def run_with(events_by_item, total):
    selection, cp = {}, Checkpoint()
    await record_etf_phase(cp, selection, "HISTORY_ONBOARDING", total=total)
    for key, states in events_by_item.items():
        await record_etf_phase(cp, selection, "HISTORY_ONBOARDING", events=[(key, s) for s in states])
    progress = etf_phase_progress({"selection": selection, "status": "RUNNING"})
    return next(p for p in progress["phases"] if p["phase"] == "HISTORY_ONBOARDING"), progress


@pytest.mark.asyncio
async def test_baseline_complete_history_zero_success_never_reports_overall_percentage():
    history, progress = await run_with(
        {"A": ["IN_PROGRESS", "FAILED"], "B": ["IN_PROGRESS", "FAILED"], "C": ["SKIPPED"], "D": ["IN_PROGRESS"]}, 10)
    assert progress["overall_percentage"] is None and progress["current_phase"] == "HISTORY_ONBOARDING"
    assert (history["succeeded"], history["failed"], history["skipped"], history["in_progress"]) == (0, 2, 1, 1)
    assert history["remaining"] == 7 and history["pending"] == 6


@pytest.mark.asyncio
async def test_exclusive_terminal_outcomes_never_exceed_total_and_partition_it():
    history, _ = await run_with({"A": ["IN_PROGRESS", "SUCCEEDED"], "B": ["REUSED"], "C": ["SKIPPED"],
                                 "D": ["IN_PROGRESS", "FAILED"], "E": ["IN_PROGRESS"]}, 8)
    terminal = history["succeeded"] + history["failed"] + history["skipped"] + history["reused"]
    assert terminal <= history["total"]
    assert terminal + history["in_progress"] + history["pending"] == history["total"]
    assert history["remaining"] == history["total"] - terminal


@pytest.mark.asyncio
async def test_retries_raise_attempt_count_but_not_terminal_counts():
    history, _ = await run_with({"A": ["IN_PROGRESS", "FAILED", "IN_PROGRESS", "SUCCEEDED"]}, 3)
    assert history["attempted"] == 1 and history["attempt_count"] == 2
    assert history["failed"] == 0 and history["succeeded"] == 1 and history["failed_attempts"] == 1


@pytest.mark.asyncio
async def test_more_items_than_total_is_rejected():
    with pytest.raises(ValueError, match="ETF_PHASE_TOTAL_EXCEEDED"):
        await run_with({"A": ["SKIPPED"], "B": ["SKIPPED"]}, 1)


def test_unobserved_phases_stay_unknown_not_zero():
    progress = etf_phase_progress({"selection": {}, "status": "RUNNING"})
    assert [p["phase"] for p in progress["phases"]] == list(PHASES)
    assert all(p["observed"] is False and p["total"] is None and p["succeeded"] is None for p in progress["phases"])
    assert progress["overall_percentage"] is None


@pytest.mark.asyncio
async def test_partial_is_a_separate_terminal_outcome_never_merged_into_succeeded():
    history, _ = await run_with({"A": ["IN_PROGRESS", "SUCCEEDED"], "B": ["IN_PROGRESS", "PARTIAL"],
                                 "C": ["IN_PROGRESS", "FAILED"], "D": ["SKIPPED"], "E": ["REUSED"]}, 7)
    assert (history["succeeded"], history["partial"], history["failed"], history["skipped"], history["reused"]) == (1, 1, 1, 1, 1)
    terminal = sum(history[k] for k in ("succeeded", "partial", "failed", "skipped", "reused"))
    assert history["remaining"] == history["total"] - terminal == 2 and history["attempted"] == 3
