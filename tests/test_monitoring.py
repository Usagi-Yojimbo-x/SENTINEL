"""Stage 7 — the R-70 monitoring triggers and the re-entry loop.

Offline: no model call. The graph test uses an in-memory checkpointer, so the
real `cache/graph/cases.sqlite` is never written.
"""

import shutil
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import agents.graph as graph_module
from agents.graph import CaseState, build, watch
from agents.schema import AccountEvent, AccountEvents
from agents.tools.monitoring import check_events
from agents.tools.policy import POLICY_CONFIG_PATH
from agents.utils import load_config
from tests.cases import case, statement

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CASE = REPO_ROOT / "Raw Files" / "C-2026-000101"


def fired(alerts, rule):
    return [a for a in alerts if a.name == rule and a.status == "warn"]


def healthy():
    # as_of 2026-08-01; revenue (매출) 100 in FY2025 and FY2024.
    return case(statements=[statement(2025), statement(2024)])


# --- R-71 payment overdue ------------------------------------------------------

def test_unpaid_payment_is_overdue_up_to_the_clock():
    events = [AccountEvent(kind="payment", on="2026-10-31")]
    assert fired(check_events(healthy(), events, "2026-11-05"), "R-71")


def test_payment_made_on_time_raises_nothing():
    events = [AccountEvent(kind="payment", on="2026-10-31", paid_on="2026-10-31")]
    assert not fired(check_events(healthy(), events, "2026-11-30"), "R-71")


def test_payment_paid_after_the_clock_still_reads_unpaid():
    events = [AccountEvent(kind="payment", on="2026-10-31", paid_on="2026-12-01")]
    [alert] = fired(check_events(healthy(), events, "2026-11-10"), "R-71")
    assert "unpaid" in alert.detail and "10 day(s)" in alert.detail


def test_nothing_after_the_clock_or_before_the_application_is_seen():
    events = [
        AccountEvent(kind="tax_arrears", on="2026-07-01"),  # before as_of 2026-08-01
        AccountEvent(kind="tax_arrears", on="2027-01-01"),  # after the clock
    ]
    assert not fired(check_events(healthy(), events, "2026-12-31"), "R-73")


# --- R-72 revenue drop ---------------------------------------------------------

def test_revenue_drop_abstains_while_the_threshold_is_unset():
    """TBD-E23 is null in the shipped config, so R-72 says so instead of guessing."""
    events = [AccountEvent(kind="revenue", on="2027-03-31", fy=2026, amount=50)]
    alerts = check_events(healthy(), events, "2027-04-01")
    assert [a.status for a in alerts if a.name == "R-72"] == ["skip"]


def test_revenue_drop_fires_against_the_prior_statement_year():
    cfg = load_config(POLICY_CONFIG_PATH)
    cfg["monitoring"]["revenue_drop_pct"]["value"] = 20
    events = [AccountEvent(kind="revenue", on="2027-03-31", fy=2026, amount=70)]
    [alert] = fired(check_events(healthy(), events, "2027-04-01", cfg), "R-72")
    assert "down 30.0%" in alert.detail


def test_revenue_drop_below_threshold_is_quiet():
    cfg = load_config(POLICY_CONFIG_PATH)
    cfg["monitoring"]["revenue_drop_pct"]["value"] = 20
    events = [AccountEvent(kind="revenue", on="2027-03-31", fy=2026, amount=90)]
    assert not fired(check_events(healthy(), events, "2027-04-01", cfg), "R-72")


# --- R-73 / R-74 ---------------------------------------------------------------

def test_new_arrears_and_delinquency_each_alert():
    events = [
        AccountEvent(kind="tax_arrears", on="2026-09-10", amount=1_000_000),
        AccountEvent(kind="cb_delinquency", on="2026-09-20"),
    ]
    assert len(fired(check_events(healthy(), events, "2026-12-31"), "R-73")) == 2


def test_covenant_trigger_abstains_visibly():
    [alert] = [a for a in check_events(healthy(), [], "2026-12-31") if a.name == "R-74"]
    assert alert.status == "skip"


# --- the loop: gate -> monitor -> gate ----------------------------------------

@pytest.mark.skipif(not SAMPLE_CASE.exists(), reason="Raw Files/ is local-only")
def test_an_alert_sends_a_granted_loan_back_to_the_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(graph_module, "JUDGE_ON", False)
    case_dir = tmp_path / "C-TEST-MONITOR"
    case_dir.mkdir()
    shutil.copy(SAMPLE_CASE / "case_input.json", case_dir)
    g = build().compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": case_dir.name}}

    from langgraph.types import Command
    result = g.invoke({"case_dir": case_dir, "asked": False}, config=config)
    while (paused := result.get("__interrupt__")):
        payload = paused[0].value
        if payload["kind"] == "inputs":
            needs = payload["needs"]
            answer = {
                "recognition_ratio": {k: 0.7 for k in needs.get("recognition_ratio", [])},
                "caps": {n: 10_000_000_000 for n in needs.get("caps", [])},
            }
        else:
            assert payload["review_type"] == "origination"
            answer = {"outcome": "approve", "note": ""}
        result = g.invoke(Command(resume=answer), config=config)

    (case_dir / "account_events.json").write_text(AccountEvents(events=[
        AccountEvent(kind="payment", on="2026-12-31"),
        AccountEvent(kind="tax_arrears", on="2027-02-01", amount=5_000_000),
    ]).model_dump_json())

    # Nothing is due yet.
    assert watch(case_dir, "2026-11-30", graph=g) is None

    # The payment is now late: back to the gate as a post-lending review.
    payload = watch(case_dir, "2027-01-15", graph=g)
    assert payload["kind"] == "gate" and payload["review_type"] == "post_lending"
    assert any(a["name"] == "R-71" for a in payload["alerts"])
    g.invoke(Command(resume={"outcome": "conditional", "note": "call the CFO"}), config=config)

    # Same clock again: nothing new, so nothing comes back.
    assert watch(case_dir, "2027-01-15", graph=g) is None

    # New arrears: back again, and this time the analyst declines.
    assert watch(case_dir, "2027-03-01", graph=g)["review_type"] == "post_lending"
    g.invoke(Command(resume={"outcome": "decline", "note": ""}), config=config)

    decisions = CaseState.model_validate(g.get_state(config).values).decisions
    assert [(d.outcome, d.review_type) for d in decisions] == [
        ("approve", "origination"),
        ("conditional", "post_lending"),
        ("decline", "post_lending"),
    ]
    with pytest.raises(ValueError, match="no granted loan"):
        watch(case_dir, "2027-06-01", graph=g)
