"""The chat, and everything it is reading from — on one screen.

Three panes. The left is every prompt and threshold the loop actually runs on,
read live from its own file: a rule the model obeys is only as trustworthy as the
text it was given, and that text is generated (`_judge_prompt`) or stored
(`policy_config.yaml`), never retyped here. The middle is the conversation, or
the policy files open for editing. The right is the case behind the turn — the
node-by-node run, what has been decided, and the conversations on record.

What this costs: a model call per submitted turn, like `agents.chat`. Opening the
page, editing policy, switching threads and reading any pane is free.
"""

import hmac
import inspect
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st
import yaml
from dotenv import load_dotenv
from pydantic import BaseModel
from streamlit_ace import st_ace

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(REPO_ROOT))

from agents.chat import CASES, CHAT_DB, CHAT_MEMORY, SYSTEM_PATH, build_agent  # noqa: E402
from agents.graph import GRAPH, JUDGE_RULES_PATH, _judge_prompt, history  # noqa: E402
from agents.tools.policy import POLICY_CONFIG_PATH  # noqa: E402
from agents.utils import load_config  # noqa: E402
from agents.tools import ratios as arithmetic  # noqa: E402
from eval.score import normalize  # noqa: E402

st.set_page_config(page_title="SENTINEL console", layout="wide")

# Read here rather than relying on the import chain: `load_dotenv` is currently
# called by tools/industry.py, which this page does not import.
load_dotenv(REPO_ROOT / ".env")


def signed_in() -> bool:
    """One username and password, checked before anything else renders.

    Closed when the credentials are unset, not open. This page shows a borrower's
    statements and writes decisions against a case, so a deploy that forgets an
    environment variable has to fail loudly rather than publish them.

    It is not a substitute for TLS — the password crosses the wire however the
    connection is made, so keep an SSH tunnel or a TLS proxy in front of this
    once it leaves localhost.
    """
    if st.session_state.get("signed in"):
        return True

    user = os.environ.get("SENTINEL_USER", "")
    password = os.environ.get("SENTINEL_PASSWORD", "")
    if not user or not password:
        st.error("Set SENTINEL_USER and SENTINEL_PASSWORD before serving this page.")
        return False

    with st.form("sign in"):
        said_user = st.text_input("username")
        said_password = st.text_input("password", type="password")
        if st.form_submit_button("sign in"):
            # Both compared with `compare_digest`, and the username too: a check
            # that returns early on the first wrong character times differently
            # for a wrong name than a wrong password.
            if hmac.compare_digest(said_user.encode(), user.encode()) & hmac.compare_digest(
                said_password.encode(), password.encode()
            ):
                st.session_state["signed in"] = True
                st.rerun()
            st.error("wrong username or password")
    return False


if not signed_in():
    st.stop()


# Every text the loop runs on, and what an edit to it reaches. All three are read
# at call time — `policy_config.yaml` inside `check_policy` and `_judge_prompt`,
# the two prompts on the call that builds the judge's message and the agent — so
# a save lands on the next turn with nothing to restart.
EDITABLE = {
    "policy_config.yaml": (
        POLICY_CONFIG_PATH,
        "yaml",
        "every threshold. check_policy reads it per case, _judge_prompt renders "
        "the delegation ladder from it.",
    ),
    "judge_rules.md": (
        JUDGE_RULES_PATH,
        "markdown",
        "the judge node's rules. The thresholds above are appended to this text, "
        "so this file states rules and never numbers.",
    ),
    "chat_system.md": (
        SYSTEM_PATH,
        "markdown",
        "the chat agent's system prompt. Saving rebuilds the agent; the "
        "conversation and its memory survive.",
    ),
}

# policy_config.yaml is untracked, so an overwrite has no copy in git to go
# back to. The prompts do, but a save between commits is just as lost.
BACKUPS = REPO_ROOT / "cache" / "policy"


@st.cache_resource
def agent_for(system: str):
    """The chat agent built on one prompt text, kept until that text changes.

    Cached on the text rather than built per rerun: `create_agent` binds its
    prompt at construction, so this is what makes an edited chat_system.md reach
    the next turn without restarting the page.
    """
    return build_agent(system)


def short(value) -> str:
    """One field, in one line. Contracts are recognised by shape, not by name.

    `DerivedValue` and `Evidence` are matched on their fields rather than
    imported and isinstance-checked, so a new sub-model of either shape prints
    properly here without this pane being edited to know about it.
    """
    if isinstance(value, BaseModel):
        fields = set(type(value).model_fields)
        if {"value", "reason"} <= fields:
            return f"{value.value}" + (f"   (unevaluated: {value.reason})" if value.reason else "")
        if {"name", "status", "detail"} <= fields:
            return f"{value.name} [{value.status}] {value.detail}"
        return f"<{type(value).__name__}>"
    if isinstance(value, list):
        return f"<{len(value)} items>"
    if isinstance(value, dict):
        return f"<{len(value)} keys>"
    return str(value)


def is_layer(value) -> bool:
    """True for a contract whose every member is `DerivedValue`-shaped.

    That is the rule `Derived`'s sub-models are held to, and it is what makes
    one worth opening inline: `derived: <DerivedFin>` hides the only thing the
    risk node produced, while a CreditCase printed to the same depth is a wall.
    """
    if not isinstance(value, BaseModel) or not type(value).model_fields:
        return False
    return all(
        isinstance(member := getattr(value, name), BaseModel)
        and {"value", "reason"} <= set(type(member).model_fields)
        for name in type(value).model_fields
    )


def sketch(value) -> str:
    """A whole state channel, small enough to read beside the conversation."""
    if value is None:
        return "None"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, BaseModel):
        lines = []
        for name in type(value).model_fields:
            member = getattr(value, name)
            if is_layer(member):
                lines.append(f"{name}:")
                lines += [f"  {inner}: {short(getattr(member, inner))}"
                          for inner in type(member).model_fields]
            else:
                lines.append(f"{name}: {short(member)}")
        return "\n".join(lines)
    if isinstance(value, list):
        return "\n".join(short(v) for v in value) or "(empty)"
    return str(value)


def node_trace(case_id: str) -> tuple[list[tuple[str, list]], object]:
    """Every node that has run on this case, oldest first, with what it changed.

    Diffed from consecutive checkpoints rather than read from
    `metadata["writes"]`, which this checkpointer does not record. The snapshot
    after a node holds the entire CaseState, so the difference between two of
    them *is* what that node did — and it stays true however a node's return
    shape changes, which a hand-kept list of channels per node would not.
    """
    config = {"configurable": {"thread_id": case_id}}
    snaps = list(reversed(list(GRAPH.get_state_history(config))))
    steps = []
    for before, after in zip(snaps, snaps[1:]):
        node = "/".join(before.next) or "(start)"
        changed = [(k, v) for k, v in after.values.items() if v != before.values.get(k)]
        steps.append((node, changed, after.values.get("case")))
    return steps, snaps[-1] if snaps else None


def clear(label: str, warning: str, store, thread_id: str) -> None:
    """A two-click delete of one thread. Both stores are gitignored.

    Behind a popover because there is no undo and no copy in git: a checkpoint
    holds an analyst's own note on a case, and the row saying a decision was made
    goes with it. One stray click should not be able to take that.
    """
    with st.popover(label):
        st.caption(warning)
        if st.button("delete", key=f"delete:{id(store)}:{thread_id}", type="primary"):
            store.delete_thread(thread_id)
            st.rerun()


def won(amount) -> str:
    """원, grouped. None stays visibly absent rather than becoming a zero."""
    return "—" if amount is None else f"{amount:,.0f}원"


def operands(fy: list[int], case) -> list[str]:
    """The line items on the fiscal years a variable used, scaled to 원.

    Through `normalize`, the same call the arithmetic makes — never `LineItem.value`
    directly. The point of this block is to be checkable against the result, and a
    figure shown in 천원 beside a ratio computed in 원 is worse than no figure.
    """
    lines = []
    for year in fy:
        statement = next((s for s in case.fin.statements if s.fy == year), None)
        if statement is None:
            continue
        lines.append(f"FY{year}")
        for section in ("balance_sheet", "income_statement"):
            items, _ = normalize({k: v.model_dump() if v else None
                                  for k, v in getattr(statement, section)})
            lines += [f"  {name}: {won(amount)}" for name, amount in items.items()]

        # Anything else on `fin` filed per year — the VAT tax base (과세표준) is
        # filed per tax period (과세기간), so V-24's denominator is not on the
        # statements at all. Found by the item carrying the year rather than by
        # naming the list, so a second per-period filing needs no edit here.
        for field, filings in case.fin:
            if field == "statements" or not isinstance(filings, list):
                continue
            for i, filing in enumerate(filings):
                if getattr(filing, "fy", None) != year:
                    continue
                amounts, _ = normalize({k: v.model_dump() for k, v in filing
                                        if isinstance(v, BaseModel)})
                lines += [f"  {field}[{i}].{k}: {won(a)}" for k, a in amounts.items()]
    return lines


def formula(name: str) -> str:
    """The formula for a derived variable, off the docstring of the function.

    A member of a `Derived` sub-model is named after the function that fills it,
    so this is read from the arithmetic rather than transcribed beside it. A name
    that matches nothing prints nothing — better than a formula that has quietly
    stopped being the one in use.
    """
    computed_by = getattr(arithmetic, name, None)
    if not callable(computed_by) or not (doc := inspect.getdoc(computed_by)):
        return ""
    # After the dash where there is one — that is the formula; the whole summary
    # otherwise, which still says what the variable is.
    first = " ".join(doc.split("\n\n")[0].split())
    return f" — {first.split('—', 1)[-1].strip() if '—' in first else first}"


def audit(value, case) -> list[str]:
    """The arithmetic behind one derived value, from what the contract recorded.

    Nothing here recomputes a formula — every operand printed was stored by the
    code that used it. `RecognizedComponent` keeps 감정평가액, the recognition
    ratio (담보인정비율) and its own result; `HeadroomComponent` keeps the cap and
    what counts against it. L2 keeps only `fy`, so for those this falls back to
    the line items of the years named, which is the operand set without claiming
    to be the formula.
    """
    if not isinstance(value, BaseModel):
        return []
    fields = set(type(value).model_fields)

    if "components" in fields and value.components:
        lines = []
        for c in value.components:
            if {"appraised_value", "ratio"} <= set(type(c).model_fields):
                lines.append(
                    f"{c.kind}: 감정평가액 {won(c.appraised_value)}"
                    f" × 담보인정비율 {c.ratio} = {won(c.recognized)}"
                    if c.recognized is not None else f"{c.kind}: — ({c.reason})"
                )
                if c.senior_liens:
                    lines.append(f"   선순위채권 {won(c.senior_liens)} — reported, "
                                 "not deducted (V-26)")
            else:
                binding = c.headroom is not None and c.headroom == value.value
                lines.append(
                    f"{c.cap}: limit (여신한도) {won(c.limit)} − committed "
                    f"{won(c.committed)} = {won(c.headroom)}"
                    + ("   <- binding" if binding else "")
                    if c.headroom is not None else f"{c.cap}: — ({c.reason})"
                )
        parts = [c.recognized for c in value.components
                 if getattr(c, "recognized", None) is not None]
        if parts and value.value is not None:
            agrees = "✓" if round(sum(parts), 2) == round(value.value, 2) else "✗"
            lines.append(f"total {won(value.value)} — components sum to "
                         f"{won(sum(parts))} {agrees}")
        if value.policy:
            lines.append(f"ratios and caps from {value.policy}")
        return lines

    # The DerivedValue shape, not an `fy` field on its own: `StatementSet.fy` is a
    # single year, and matching that walks a whole CreditCase into this branch.
    if {"value", "fy", "reason"} <= fields and isinstance(value.fy, list):
        if not value.fy:
            return [f"no fiscal year used ({value.reason})"] if value.reason else []
        lines = [f"= {value.value}" if value.value is not None
                 else f"unevaluated: {value.reason} [{value.cause}]"]
        for year, why in getattr(value, "skipped", {}).items():
            lines.append(f"FY{year} skipped: {why}")
        return lines + operands(value.fy, case)

    nested = []
    for name in type(value).model_fields:
        inner = audit(getattr(value, name), case)
        if inner:
            nested.append(f"{name}{formula(name)}")
            nested += [f"  {line}" for line in inner]
    return nested


def threads() -> list[tuple[str, int]]:
    """Every conversation in the store, with its checkpoint count.

    The table does not exist until the first turn is written, so a fresh clone —
    or a deleted store — must read as empty rather than raise.
    """
    with sqlite3.connect(CHAT_DB) as conn:
        try:
            return list(conn.execute(
                "select thread_id, count(*) from checkpoints group by thread_id order by 1"
            ))
        except sqlite3.OperationalError:
            return []


def cases_touched(messages: list) -> list[str]:
    """Case ids this conversation has opened, in the order it opened them."""
    seen: list[str] = []
    for m in messages:
        for call in getattr(m, "tool_calls", None) or []:
            case_id = call["args"].get("case_id")
            if case_id and case_id not in seen:
                seen.append(case_id)
    return seen


def refuse(name: str, text: str) -> str | None:
    """Why this text must not be written, or None if it may be.

    `check_policy` reads every threshold by name and indexes `value` and
    `source` without a default, so a dropped key is a KeyError several stages
    later, on a case, with the file that caused it already saved. Catching it at
    the save is the difference between a rejected edit and a broken pipeline.
    """
    path, kind, _ = EDITABLE[name]
    if kind != "yaml":
        return None
    try:
        new = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return f"not valid YAML: {e}"
    if not isinstance(new, dict):
        return "the file has to be a mapping of blocks"

    live = load_config(path)
    if absent := [k for k in live if k not in new]:
        return f"missing top-level block: {', '.join(absent)}"
    for block in ("thresholds", "authority"):
        if gone := [k for k in live[block] if k not in new[block]]:
            return f"{block} no longer names {', '.join(gone)}, and a rule reads it by name"
        for key, entry in new[block].items():
            if not isinstance(entry, dict) or "value" not in entry:
                return f"{block}.{key} needs a value"
            if "source" not in entry:
                return (f"{block}.{key} needs a source tag (bank, fixture or inferred) — "
                        "a number with no provenance is indistinguishable from a guess")
    return None


def save(name: str, text: str) -> Path:
    """Write the file, keeping the version it replaced. Returns the backup path.

    The text is written as typed rather than parsed and re-dumped, because the
    comments in `policy_config.yaml` carry the provenance argument for each
    number — "ASK THE BANK before this number decides anything" is the most
    load-bearing line in the file and no YAML round-trip preserves it.
    """
    path, _, _ = EDITABLE[name]
    BACKUPS.mkdir(parents=True, exist_ok=True)
    kept = BACKUPS / f"{path.name}.{datetime.now():%Y%m%dT%H%M%S}"
    kept.write_text(path.read_text())
    path.write_text(text)
    return kept


def editor() -> None:
    """The three files in an Ace editor. Raw, validated on save, previous kept."""
    st.subheader("Prompts and policy")
    name = st.radio("file", list(EDITABLE), horizontal=True, label_visibility="collapsed")
    path, language, effect = EDITABLE[name]
    st.caption(effect)

    on_disk = path.read_text()
    # The editor keeps its own buffer, so a new `value` on a rerun does not reach
    # it. Bumping the key remounts it — the one way a save or a revert can put the
    # file's own text back in the box.
    revision = st.session_state.setdefault(f"revision:{name}", 0)
    text = st_ace(
        value=on_disk,
        language=language,
        theme="monokai" if getattr(st.context.theme, "type", None) == "dark" else "github",
        keybinding="vscode",
        height=440,
        font_size=13,
        tab_size=2,
        wrap=True,
        show_gutter=True,
        key=f"ace:{name}:{revision}",
    ) or on_disk

    edited = text != on_disk
    left, right, _ = st.columns([1, 1, 4])
    if left.button("save", type="primary", disabled=not edited):
        if problem := refuse(name, text):
            st.error(problem)
        else:
            kept = save(name, text)
            st.session_state[f"revision:{name}"] = revision + 1
            st.success(f"saved. previous version kept at {kept.relative_to(REPO_ROOT)}")
            st.rerun()
    if right.button("revert", disabled=not edited):
        st.session_state[f"revision:{name}"] = revision + 1
        st.rerun()

    if edited:
        st.caption("unsaved." + (" Bump `version` and `as_of` if a threshold changed — "
                                "they are what a decided case is read back against."
                                if language == "yaml" else ""))
    else:
        st.caption("Ctrl+Enter (⌘+Enter) hands your edit to the page; save then writes it.")


# --- left: what the loop is running on ------------------------------------

with st.sidebar:
    st.subheader("Prompts and policy")
    st.caption("Read from source on every rerun, and editable below.")

    for name, (path, language, _) in EDITABLE.items():
        with st.expander(name):
            st.code(path.read_text(), language=language)

    with st.expander("judge prompt, as rendered — graph._judge_prompt()"):
        st.caption("judge_rules.md with the ladder interpolated from "
                   "policy_config.yaml, at call time. Verbatim what the judge is sent.")
        st.code(_judge_prompt(), language=None)

    editing = st.toggle("edit these files")
    panel = st.toggle("show the object pane", value=True)
    thread = st.text_input("conversation thread", value="officer")

config = {"configurable": {"thread_id": thread}}
AGENT = agent_for(SYSTEM_PATH.read_text())
messages = AGENT.get_state(config).values.get("messages", [])

# --- middle: the conversation, or the policy behind it --------------------

# Hidden rather than narrowed: the pane exists to be read closely — a message
# stream and a decision log are unreadable squeezed, and a long case answer
# wants the width more than the objects behind it do.
if panel:
    chat_pane, side_pane = st.columns([3, 2], gap="large")
else:
    chat_pane, side_pane = st.container(), None

with chat_pane:
    if editing:
        editor()
    else:
        st.subheader(f"Case assistant — {thread}")
        transcript = st.container(height=560)
        with transcript:
            for m in messages:
                if m.type == "human":
                    st.chat_message("user").markdown(m.text)
                elif m.type == "ai" and m.text.strip():
                    st.chat_message("assistant").markdown(m.text)

        if said := st.chat_input("ask about a case"):
            with transcript:
                st.chat_message("user").markdown(said)
            with st.spinner("thinking — this is the billed part"):
                AGENT.invoke({"messages": [{"role": "user", "content": said}]}, config=config)
            st.rerun()

# --- right: the case behind the turn -------------------------------------

if side_pane is not None:
    with side_pane:
        conversations, decisions, nodes = st.tabs(["conversations", "decisions", "nodes"])

        with conversations:
            st.caption(f"{len(messages)} messages remembered in `{thread}`")
            for name, count in threads():
                st.markdown(f"**{name}** — {count} checkpoints")
                clear(f"clear {name}",
                      f"Deletes every message in `{name}`. Cases and their decisions "
                      "are in another store and are untouched.",
                      CHAT_MEMORY, name)
            st.caption(f"store: {CHAT_DB.relative_to(REPO_ROOT)}")

        with decisions:
            touched = cases_touched(messages)
            if not touched:
                st.caption("no case opened in this conversation yet")
            for case_id in touched:
                st.markdown(f"**{case_id}**")
                past = history(CASES / case_id)
                if not past:
                    st.caption("  no decision recorded")
                for d in past:
                    note = f" — {d.note}" if d.note else ""
                    st.markdown(f"- `{d.at}` **{d.outcome}**{note}")
                clear(f"clear {case_id}",
                      "Deletes this case's whole thread — every decision and note on "
                      "it, and the pipeline run behind the nodes tab. The case file "
                      "itself is untouched, so opening it again runs it from scratch.",
                      GRAPH.checkpointer, case_id)

        with nodes:
            touched = cases_touched(messages)
            if not touched:
                st.caption("open a case in the chat, then its pipeline shows up here")
            else:
                case_id = st.selectbox("case", touched, index=len(touched) - 1,
                                       label_visibility="collapsed")
                steps, last = node_trace(case_id)
                if last is not None and last.next:
                    st.caption(f"paused before {'/'.join(last.next)}")
                run = st.container(height=480)
                with run:
                    for node, changed, case in steps:
                        st.markdown(f"**{node}**")
                        if not changed:
                            st.caption("changed nothing")
                        for channel, value in changed:
                            st.caption(channel)
                            st.code(sketch(value), language=None)
                            if case is not None and (shown := audit(value, case)):
                                with st.expander("evidence"):
                                    st.code("\n".join(shown), language=None)
                            if isinstance(value, BaseModel):
                                with st.expander("every field"):
                                    st.json(value.model_dump(mode="json"), expanded=False)
                            elif isinstance(value, list) and value and isinstance(value[0], BaseModel):
                                with st.expander("every field"):
                                    st.json([v.model_dump(mode="json") for v in value],
                                            expanded=False)
