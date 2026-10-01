"""A conversation over the graph. The model routes; it never carries a figure.

Every tool here drives `agents.graph` and returns text **rendered by Python from
the typed state**. The model chooses which case to open and what to say about it;
it is never handed an operand it could recombine, so the failures a chat loop
invites — a retyped statement, a translated collateral type (종류), a restated
formula — have nothing to act on.

What this costs: a model call per turn. The graph itself stays free.
"""

import sqlite3
import sys
from pathlib import Path

import yaml
from langchain.agents import create_agent
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .graph import GRAPH, OUTCOMES, REPO_ROOT, CaseState, history

CASES = REPO_ROOT / "Raw Files"

# The conversation's own store, separate from the cases'. A thread here is one
# officer's session and holds whatever they typed; a thread in cases.sqlite is a
# case file and holds decisions. Mixing them would put chat turns inside the
# record an analyst reopens.
CHAT_DB = REPO_ROOT / "cache" / "graph" / "chat.sqlite"

with open(Path(__file__).resolve().parent / "industry_config.yml") as f:
    config = yaml.safe_load(f)
# `chat_model` if the file names one, else the industry agent's. Falling back
# rather than requiring the key keeps a config written before this split working.
MODEL = config.get("chat_model") or config["model"]

SYSTEM_PATH = Path(__file__).resolve().parent / "prompts" / "chat_system.md"


def _config(case_id: str) -> dict:
    return {"configurable": {"thread_id": case_id}}


def _pending(case_id: str) -> dict | None:
    """The interrupt this case is sitting on, if any."""
    snapshot = GRAPH.get_state(_config(case_id))
    return snapshot.interrupts[0].value if snapshot.interrupts else None


def _render(payload: dict) -> str:
    """The graph's own values as text. The only place a figure becomes a string."""
    if payload["kind"] == "inputs":
        lines = ["This case needs the bank's own figures before it can be assessed:"]
        for kind in payload["needs"].get("recognition_ratio", []):
            lines.append(f"  recognition ratio (담보인정비율) for {kind} — a fraction")
        for name in payload["needs"].get("caps", []):
            lines.append(f"  {name} lending limit (여신한도) — whole 원")
        return "\n".join(lines)

    lines = [payload["case"]]
    for d in payload["history"]:
        lines.append(f"  decided {d['at']}: {d['outcome']}"
                     + (f" — {d['note']}" if d["note"] else ""))
    # `.get`, because this payload may have been stored by an earlier version of
    # the graph: a checkpoint is replayed as it was written, so a thread paused
    # before `recommend` existed has no recommendation in it. Saying that plainly
    # beats a KeyError the model would report as "the pipeline produced none".
    if (r := payload.get("recommendation")) is None:
        lines.append("  recommendation: none in this saved case — rerun it to get one")
    else:
        lines.append(f"  recommendation: {r['verdict']} -> {r['route']}")
        lines.append(f"    {r['reason']}")
    for f in payload["findings"] + payload["flags"]:
        lines.append(f"  {f['name']} [{f['status']}] {f['detail']}")
    if not payload["flags"]:
        lines.append("  no policy flag fired")
    for layer, members in payload["derived"].items():
        for name, value in members.items():
            lines.append(f"  {layer}.{name}: {value['value']}"
                         + (f"  (unevaluated: {value['reason']})" if value["reason"] else ""))
    return "\n".join(lines)


@tool
def list_cases() -> str:
    """Every case folder available."""
    return "\n".join(sorted(p.name for p in CASES.iterdir() if p.name.startswith("C-")))


def _settled(case_id: str) -> str:
    """A case that ran past the gate: its recommendation and what was decided.

    Without this a decided case reports nothing — the interrupt it was rendered
    from is gone, and the officer asking about it again would be told there is
    nothing pending rather than what the pipeline concluded.
    """
    state = CaseState.model_validate(GRAPH.get_state(_config(case_id)).values)
    lines = [state.case.corp.corp_name if state.case else case_id]
    if state.recommendation:
        r = state.recommendation
        lines += [f"  recommendation: {r.verdict} -> {r.route}", f"    {r.reason}"]
    for d in state.decisions:
        lines.append(f"  decided {d.at}: {d.outcome}"
                     + (f" — {d.note}" if d.note else ""))
    return "\n".join(lines)


@tool
def open_case(case_id: str, rerun: bool = False) -> str:
    """Show one case: its recommendation, its flags, and any decision on it.

    A case already decided is shown as it was left, not run again — rerunning
    rebuilds it from the file, which discards the bank figures the officer gave
    and asks for them afresh. Pass rerun to do that deliberately, after the file
    has changed.
    """
    if not rerun and _pending(case_id) is None and history(CASES / case_id):
        return _settled(case_id)

    GRAPH.invoke({"case_dir": CASES / case_id, "asked": False}, config=_config(case_id))
    payload = _pending(case_id)
    return _render(payload) if payload else _settled(case_id)


@tool
def answer_inputs(
    case_id: str,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Supply the bank figures open_case asked for, then continue the case."""
    answer = {"recognition_ratio": recognition_ratio or {},
              "caps": {"single_borrower": cap_single, "group": cap_group}}
    GRAPH.invoke(Command(resume=answer), config=_config(case_id))
    payload = _pending(case_id)
    return _render(payload) if payload else "the case finished without reaching the gate"


@tool
def decide(case_id: str, outcome: str, note: str = "") -> str:
    """Record the officer's decision. Their words, never yours."""
    if outcome not in OUTCOMES:
        return f"not a decision: use one of {', '.join(OUTCOMES)}"
    GRAPH.invoke(Command(resume={"outcome": outcome, "note": note}), config=_config(case_id))
    return f"recorded: {outcome}" + (f" — {note}" if note else "")


@tool
def case_history(case_id: str) -> str:
    """Every decision ever logged against this case."""
    past = history(CASES / case_id)
    if not past:
        return "no decision has been made on this case"
    return "\n".join(f"{d.at}  {d.outcome}" + (f" — {d.note}" if d.note else "") for d in past)


CHAT_DB.parent.mkdir(parents=True, exist_ok=True)
CHAT_MEMORY = SqliteSaver(sqlite3.connect(CHAT_DB, check_same_thread=False))

def build_agent(system: str):
    """The loop, over one prompt text.

    A parameter rather than a read, because `create_agent` binds the prompt at
    construction: an edited file reaches a caller that rebuilds, and silently
    does not reach one that imported the agent an hour ago. The checkpointer is
    shared, so a rebuild keeps every conversation.
    """
    return create_agent(
        model=f"{MODEL['provider']}:{MODEL['identifier']}",
        tools=[list_cases, open_case, answer_inputs, decide, case_history],
        system_prompt=system,
        checkpointer=CHAT_MEMORY,
    )


AGENT = build_agent(SYSTEM_PATH.read_text())


def chat(thread: str = "officer") -> None:
    """One terminal conversation, resumed from its own thread.

    Naming a different thread starts a separate conversation with its own
    memory; the same name picks up where it left off, across processes.
    """
    config = {"configurable": {"thread_id": thread}}

    remembered = AGENT.get_state(config).values.get("messages", [])
    print(f"case assistant [{thread}] — {len(remembered)} messages remembered")
    print("ask about a case, or 'exit'")

    while True:
        try:
            said = input("\n> ").strip()
        except EOFError:
            return
        if said.lower() in {"exit", "quit"}:
            return
        if not said:
            continue

        reply = AGENT.invoke({"messages": [{"role": "user", "content": said}]}, config=config)
        print(f"\n{reply['messages'][-1].text}")


if __name__ == "__main__":
    chat(sys.argv[1] if len(sys.argv) > 1 else "officer")
