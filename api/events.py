"""What the analyst did, as opposed to what they decided.

The decision itself is already recorded by the graph — it is the resume value of
the gate's interrupt, and it lives in the checkpoint. This records the behaviour
*around* the decision: when the case was opened, which pieces of evidence were
expanded, how long the analyst had the case on screen before choosing.

That is the measurement §2.2 of the manuscript needs, and it is the one thing
Streamlit could not supply: expanding a panel there is a full script re-run with
no event to record, so "whether they opened the evidence behind each claim" was
unobservable. Here it is one POST.

Kept in its own SQLite file rather than beside the checkpoints, because these are
research observations about a person and the checkpoints are the bank's record of
a case. Mixing them would make the decision log impossible to hand over without
also handing over the analyst's behaviour.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parent.parent
EVENT_DB = REPO_ROOT / "cache" / "events" / "analyst.sqlite"

# The kinds that may be written. A closed list, because an open one becomes a
# pile of near-synonyms within a week and nothing can be counted afterwards.
KINDS = (
    "case_opened",      # the review screen was rendered for this case
    "evidence_opened",  # a panel was expanded; `detail` names which
    "evidence_closed",  # collapsed again — a glance and a read differ
    "inputs_supplied",  # the analyst answered the mid-run request for bank figures
    "decision",         # `detail` carries the outcome and the note's length
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    analyst TEXT NOT NULL,
    case_id TEXT NOT NULL,
    kind    TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_case ON events (case_id, at);
"""


def _connect() -> sqlite3.Connection:
    EVENT_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(EVENT_DB, check_same_thread=False)
    conn.executescript(SCHEMA)
    return conn


def record(analyst: str, case_id: str, kind: str, **detail) -> None:
    """One observation. Unknown kinds raise rather than being stored.

    A typo in a kind would otherwise sit in the table looking like data and
    silently split a count in two.
    """
    if kind not in KINDS:
        raise ValueError(f"not an event kind: {kind} (expected one of {KINDS})")

    with _connect() as conn:
        conn.execute(
            "INSERT INTO events (at, analyst, case_id, kind, detail) VALUES (?,?,?,?,?)",
            (
                datetime.now().isoformat(timespec="seconds"),
                analyst,
                case_id,
                kind,
                json.dumps(detail, ensure_ascii=False),
            ),
        )


def for_case(case_id: str) -> list[dict]:
    """Every event on one case, oldest first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT at, analyst, kind, detail FROM events WHERE case_id = ? ORDER BY at, id",
            (case_id,),
        ).fetchall()

    return [
        {"at": at, "analyst": who, "kind": kind, "detail": json.loads(detail)}
        for at, who, kind, detail in rows
    ]


def verification(case_id: str) -> dict:
    """The §2.2 summary for one case: did the analyst check, and for how long.

    `seconds_to_decision` is measured from the *last* opening before the
    decision, not the first. A case opened, left, and returned to an hour later
    would otherwise report an hour of scrutiny that nobody performed.
    """
    events = for_case(case_id)
    opened = [e for e in events if e["kind"] == "case_opened"]
    decided = next((e for e in events if e["kind"] == "decision"), None)
    panels = {
        e["detail"].get("panel")
        for e in events
        if e["kind"] == "evidence_opened" and e["detail"].get("panel")
    }

    seconds = None
    if decided and opened:
        last = max(
            (e["at"] for e in opened if e["at"] <= decided["at"]), default=None
        )
        if last:
            seconds = int(
                (
                    datetime.fromisoformat(decided["at"])
                    - datetime.fromisoformat(last)
                ).total_seconds()
            )

    return {
        "opens": len(opened),
        "panels_opened": sorted(panels),
        "seconds_to_decision": seconds,
        "decided": decided["detail"].get("outcome") if decided else None,
    }
