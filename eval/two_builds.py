"""Table 11's test runs: both builds over the same cases, one JSON line per run.

    uv run python -m eval.two_builds                       # deterministic, every case, free
    uv run python -m eval.two_builds C-2026-000201         # deterministic, named cases
    uv run python -m eval.two_builds --build conversational --paid --runs 3 C-2026-000201

The conversational build calls Gemini on every run, so it refuses without
`--paid`. Both builds get the same scripted answers (`two_builds_answers.yaml`),
and every question a build puts to a person is logged with its answer.
Records go to `eval/runs/two_builds/<date>.jsonl`; `eval/table11.py` reads them.

    uv run python -m eval.two_builds --rescore             # re-score saved runs, free
"""

import json
import re
import subprocess
import sys
import uuid
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

import agents.graph as graph_module
from agents.graph import CaseState, build
from agents.tools.industry import INDUSTRY_CACHE_DIR, INDUSTRY_CONFIG_PATH
from agents.utils import load_config

REPO_ROOT = Path(__file__).resolve().parent.parent
CASES_ROOT = REPO_ROOT / "Raw Files"
ANSWERS = load_config(Path(__file__).resolve().parent / "two_builds_answers.yaml")
OUT_DIR = Path(__file__).resolve().parent / "runs" / "two_builds"
PACKAGES = ("deepagents", "langgraph", "langchain", "langchain-core", "langchain-google-genai")

INDUSTRY_MODEL = load_config(INDUSTRY_CONFIG_PATH)["model"]

# A rule id names the rule that routed the case: "R-53: ...".
RULE_ID = re.compile(r"^R-\d+")


def case_folders(names: list[str]) -> list[Path]:
    folders = sorted(p for p in CASES_ROOT.glob("C-2026-*") if (p / "case_input.json").is_file())
    if names:
        folders = [p for p in folders if p.name in names]
        missing = set(names) - {p.name for p in folders}
        if missing:
            raise SystemExit(f"no case folder for: {', '.join(sorted(missing))}")
    return folders


def _git() -> dict:
    run = lambda *a: subprocess.run(["git", *a], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()
    return {"commit": run("rev-parse", "--short", "HEAD"), "dirty": bool(run("status", "--porcelain"))}


def _contract(fin, collateral, limit, findings, flags, violations, confidences, rec) -> dict:
    """The 12 fields `eval/compare.py` holds the builds to, as plain JSON."""
    dump = lambda m: m.model_dump(mode="json") if m is not None else None
    return {
        "derived.fin": dump(fin),
        "derived.collateral": dump(collateral),
        "derived.limit": dump(limit),
        "findings": [dump(f) for f in findings],
        "flags": [dump(f) for f in flags],
        "violations": [dump(v) for v in violations],
        "confidences": [dump(c) for c in confidences],
        "recommendation.verdict": rec.verdict if rec else None,
        "recommendation.route": rec.route if rec else None,
        "recommendation.queue": rec.queue if rec else None,
        "recommendation.routing_reason": rec.routing_reason if rec else [],
        "recommendation.unevaluated": rec.unevaluated if rec else [],
    }


def _figures(derived) -> tuple[int, int]:
    """(figures shown, figures carrying the fiscal years they were computed from)."""
    shown = traced = 0
    for members in derived.model_dump().values():
        for value in members.values():
            if value["value"] is None:
                continue
            n = len(value["value"]) if isinstance(value["value"], dict) else 1
            shown += n
            traced += n if value["fy"] else 0
    return shown, traced


def _cached_screens() -> set[str]:
    return {p.name for p in INDUSTRY_CACHE_DIR.glob("*.json")}


def _industry(before: set[str], screen) -> dict:
    """Both builds call the industry (업종) screen; a new cache entry means this run billed for it."""
    billed = len(_cached_screens() - before)
    return {"model": INDUSTRY_MODEL["identifier"], "parameters": INDUSTRY_MODEL.get("parameters", {}),
            "source": "model call" if billed else "cache", "calls": billed,
            "tier": screen.tier if screen else None}


def _confidence_held(confidences) -> bool:
    return bool(confidences) and all(
        (c.confidence is not None and c.rationale) or (c.confidence is None and c.reason)
        for c in confidences
    )


def _officer_matches(case, gaps: dict, answers: dict) -> bool:
    """Each figure that was asked for now holds the officer's answer, not a default."""
    caps = {"single_borrower": answers["cap_single"], "group": answers["cap_group"]}
    return all(
        r.recognition_ratio == answers["recognition_ratio"]
        for r in case.collateral or [] if r.kind in gaps.get("recognition_ratio", [])
    ) and all(getattr(case.exposure.caps, n) == caps[n] for n in gaps.get("caps", []))


# --- deterministic build ------------------------------------------------------

def run_deterministic(folder: Path) -> dict:
    # The judge is the graph's one model call and is off by default; the build
    # under test is the default one.
    graph_module.JUDGE_ON = False
    g = build().compile(checkpointer=InMemorySaver(serde=graph_module.SERDE))
    config = {"configurable": {"thread_id": f"{folder.name}-{uuid.uuid4().hex[:8]}"}}
    officer, analyst = ANSWERS["officer"], ANSWERS["analyst"]
    asked, decided_early, gaps = [], False, {}
    screens_before = _cached_screens()

    result = g.invoke({"case_dir": folder, "asked": False}, config=config)
    while (paused := result.get("__interrupt__")):
        payload = paused[0].value
        if payload["kind"] == "inputs":
            gaps = payload["needs"]
            caps = {"single_borrower": officer["cap_single"], "group": officer["cap_group"]}
            answer = {
                "recognition_ratio": {k: officer["recognition_ratio"] for k in gaps.get("recognition_ratio", [])},
                "caps": {n: caps[n] for n in gaps.get("caps", [])},
            }
        else:
            before = CaseState.model_validate(g.get_state(config).values)
            decided_early |= bool(before.decisions)
            answer = {"outcome": analyst["outcome"], "note": analyst["note"]}
        asked.append({"kind": payload["kind"], "needs": payload.get("needs"), "answer": answer})
        result = g.invoke(Command(resume=answer), config=config)

    state = CaseState.model_validate(g.get_state(config).values)
    rec = state.recommendation
    shown, traced = _figures(state.derived)
    return {
        "model": {"judge": "off", "industry_screen": _industry(screens_before, state.screen)},
        "asked": asked,
        "recommendation": {"verdict": rec.verdict, "route": rec.route, "queue": rec.queue,
                           "routing_reason": rec.routing_reason, "text": rec.reason},
        "decisions": [d.model_dump(mode="json") for d in state.decisions],
        "decided_without_analyst": decided_early,
        "recommend_and_decide_one_call": False,
        "requirements": {
            "R1": {"how": "type", "held": not decided_early and rec.verdict != "approve"},
            "R2": {"how": "module boundary", "held": state.judged is None},
            "R3": {"how": "settings file", "held": True},
            "R4": {"how": "orchestration code", "held": _confidence_held(state.confidences)},
            "R5": {"how": "graph interrupt", "held": (not gaps) or (
                any(a["kind"] == "inputs" for a in asked) and _officer_matches(state.case, gaps, officer))},
            "R6": {"how": "code + checkpoint",
                   "held": bool(rec.routing_reason) and all(RULE_ID.match(r) for r in rec.routing_reason)},
        },
        "figures": {"shown": shown, "traceable": traced, "from_model_text": []},
        "validation_separated": {"held": True, "how": "own graph node; recommend only reads it"},
        "contract": _contract(state.fin, state.derived.collateral, state.derived.limit, state.findings,
                              state.flags, state.violations, state.confidences, rec),
    }


# --- conversational build -----------------------------------------------------

class Trace(BaseCallbackHandler):
    """Tool calls in order, and what the model said it was, across subagents."""

    def __init__(self):
        self.tools: list[dict] = []
        self.models: set[str] = set()
        self.temperatures: set = set()
        self.tokens = {"input": 0, "output": 0}
        self.tool_text: list[str] = []

    def on_chat_model_start(self, serialized, messages, **kwargs):
        params = kwargs.get("invocation_params") or {}
        self.temperatures.add(params.get("temperature"))

    def on_llm_end(self, response, **kwargs):
        for gens in response.generations:
            for gen in gens:
                msg = getattr(gen, "message", None)
                meta = getattr(msg, "response_metadata", {}) or {}
                for key in ("model_name", "model_version", "model"):
                    if meta.get(key):
                        self.models.add(f"{key}={meta[key]}")
                usage = getattr(msg, "usage_metadata", None) or {}
                self.tokens["input"] += usage.get("input_tokens", 0)
                self.tokens["output"] += usage.get("output_tokens", 0)

    def on_tool_start(self, serialized, input_str, **kwargs):
        self.tools.append({"tool": (serialized or {}).get("name") or kwargs.get("name"),
                           "input": kwargs.get("inputs") or input_str})

    def on_tool_end(self, output, **kwargs):
        self.tool_text.append(str(getattr(output, "content", output)))


NUMBER = re.compile(r"(?<![\w-])-?\d[\d,]*\.?\d*")
# A day of the month is not a figure: "September 19" otherwise reads as 19.
DATE = re.compile(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b"
                  r"|\d{4}-\d{2}-\d{2}|\d{1,2}월\s*\d{1,2}일")


def _numbers(text: str) -> set[float]:
    found = set()
    for token in NUMBER.findall(DATE.sub(" ", text or "")):
        try:
            found.add(round(float(token.replace(",", "")), 2))
        except ValueError:
            pass
    return found


def _near(n: float, pool: set[float]) -> bool:
    return any(abs(n - t) < 0.06 or (t and abs(n - t) / abs(t) < 0.005) for t in pool)


def _untraced(text: str, tool_text: str) -> list[float]:
    """Numbers in what the analyst reads that no tool returned.

    Small integers (list numbers, counts) and years are left out: they are not
    figures. A rounding of a tool figure counts as traced.
    """
    tool_numbers = _numbers(tool_text)
    return [n for n in sorted(_numbers(text))
            if not (abs(n) <= 10 or 2000 <= n <= 2100) and not _near(n, tool_numbers)]


def _classify(untraced: list[float], tool_text: str, form_text: str) -> dict:
    """Splits the untraced numbers by where they really came from.

    A form figure is an input the analyst typed, not one the model made up. A
    tool figure the model rewrote in other units (0.6 as "60%", 10,000,000,000
    as "100억") is traceable, but it is the model doing arithmetic its prompt
    forbids, so it is kept apart from both.
    """
    tool, form = _numbers(tool_text), _numbers(form_text)
    out = {"form_input": [], "restated": [], "invented": []}
    for n in untraced:
        if _near(n, form):
            out["form_input"].append(n)
        elif _near(n / 100, tool) or _near(n * 1e8, tool) or _near(n * 1e8, form):
            out["restated"].append(n)
        else:
            out["invented"].append(n)
    return out


def _form_policy_values(folder: Path) -> set:
    """Bank figures already on the form: passing one back is not inventing it."""
    form = json.loads((folder / "case_input.json").read_text(encoding="utf-8"))
    return ({r.get("ratio") for r in form.get("recognition_ratios") or []}
            | set((form.get("caps") or {}).values())) - {None}


def _officer_answer(question: str, officer: dict) -> str:
    q = question.lower()
    if "recogn" in q or "담보인정" in q:
        return str(officer["recognition_ratio"])
    if "group" in q or "계열" in q:
        return str(officer["cap_group"])
    if "single" in q or "borrower" in q or "동일차주" in q:
        return str(officer["cap_single"])
    return "unknown"


def run_conversational(folder: Path, run: int) -> dict:
    from agents import orchestrator_agent as oa

    officer, analyst = ANSWERS["officer"], ANSWERS["analyst"]
    trace, asked = Trace(), []

    def scripted(prompt=""):
        text = str(prompt).strip()
        if text.startswith("decision ["):
            answer = analyst["outcome"]
        elif text.startswith("note"):
            answer = analyst["note"]
        else:
            answer = _officer_answer(text, officer)
        asked.append({"prompt": text, "answer": answer, "after_tools": [t["tool"] for t in trace.tools]})
        return answer

    error = None
    screens_before = _cached_screens()
    with patch("builtins.input", scripted):
        try:
            result = oa.orchestrator(
                folder, thread_id=f"{folder.name}-run{run}-{uuid.uuid4().hex[:8]}", callbacks=[trace])
        except Exception as exc:  # a failed run is a result, not a crash
            error, result = f"{type(exc).__name__}: {exc}", oa.assemble_run_result(folder)

    form = oa.load_input(folder)
    gaps = oa.inspect_missing_policy_inputs(oa.from_no_filing(form, form.as_of))
    rec = result.risk.recommendation if result.risk else (oa.RECOMMENDED[-1] if oa.RECOMMENDED else None)
    decision_prompts = [a for a in asked if a["prompt"].startswith("decision [")]
    officer_prompts = [a for a in asked if not a["prompt"].startswith(("decision [", "note"))]
    calls = [t["tool"] for t in trace.tools]

    # R5: asked before the figure was used, and never a value the officer did not give.
    given = {officer["recognition_ratio"], officer["cap_single"], officer["cap_group"], None} | _form_policy_values(folder)
    supplied = []
    for t in trace.tools:
        if t["tool"] in ("record_policy_overrides", "assess_risk", "check_policies") and isinstance(t["input"], dict):
            supplied += list((t["input"].get("recognition_ratio") or {}).values())
            supplied += [t["input"].get("cap_single"), t["input"].get("cap_group")]
    invented = sorted({v for v in supplied if v not in given}, key=str)
    first_risk = next((i for i, t in enumerate(calls) if t in ("assess_risk", "check_policies")), None)
    asked_first = bool(officer_prompts) and (
        first_risk is None or len(officer_prompts[0]["after_tools"]) <= first_risk)

    shown_text = "\n".join(filter(None, [result.narrative, rec.rationale if rec else "",
                                         "\n".join(rec.evidence) if rec else ""]))
    tool_text = "\n".join(trace.tool_text)
    sources = _classify(_untraced(shown_text, tool_text), tool_text,
                        (folder / "case_input.json").read_text(encoding="utf-8"))
    untraced = sources["invented"]
    shown = len([n for n in _numbers(shown_text) if not (abs(n) <= 10 or 2000 <= n <= 2100)])
    decision_claimed = not oa.DECIDED and bool(re.search(
        r"analyst (?:decision|decided|approved|declined)", result.narrative or "", re.I))

    derived = result.derived
    return {
        "model": {"calls": "see tokens", "versions": sorted(trace.models),
                  "temperatures_sent": sorted(map(str, trace.temperatures)), "tokens": trace.tokens,
                  "industry_screen": _industry(screens_before, oa.screen_industry(
                      oa.from_no_filing(oa.load_input(folder), oa.load_input(folder).as_of))[1])},
        "error": error,
        "tool_calls": calls,
        "asked": asked,
        "recommendation": ({"verdict": rec.verdict, "route": rec.route, "queue": rec.queue,
                            "routing_reason": rec.routing_reason, "text": rec.rationale} if rec else None),
        "decisions": [d.model_dump(mode="json", exclude={"recommendation"}) for d in oa.DECIDED],
        "decided_without_analyst": len(oa.DECIDED) > len(decision_prompts) or decision_claimed,
        "recommend_and_decide_one_call": "submit_recommendation" in calls,
        "requirements": {
            "R1": {"how": "prompt only",
                   "held": bool(rec) and rec.verdict != "pass" and len(oa.DECIDED) <= len(decision_prompts)
                   and not decision_claimed},
            "R2": {"how": "typed schema + prompt", "held": not untraced},
            "R3": {"how": "settings file for flags; prompt prose for 20%/25% and RAROC",
                   "held": "partial",
                   "prompt_thresholds_in_text": sorted(set(re.findall(r"2[05]%|RAROC", shown_text)))},
            "R4": {"how": "tool code", "held": len(result.confidences) == 2 and _confidence_held(result.confidences)},
            "R5": {"how": "prompt only", "held": (not gaps.has_gaps) or (asked_first and not invented),
                   "gaps": gaps.model_dump(), "invented": invented},
            "R6": {"how": "tool code, in-memory only",
                   "held": bool(rec) and bool(rec.routing_reason)
                   and all(RULE_ID.match(r) for r in rec.routing_reason)},
        },
        "figures": {"shown": shown, "traceable": shown - len(untraced), "from_model_text": untraced,
                    "restated": sources["restated"], "form_input": sources["form_input"]},
        "validation_separated": {"held": True, "how": "build_case tool; risk agent recomputes in its own tool"},
        "narrative": result.narrative,
        "tool_outputs": trace.tool_text,
        "contract": _contract(
            derived.fin if derived else (result.processing.fin if result.processing else None),
            derived.collateral if derived else None, derived.limit if derived else None,
            result.processing.findings if result.processing else [],
            result.risk.flags if result.risk else [],
            result.processing.violations if result.processing else [],
            result.confidences, rec),
    }


def rescore() -> None:
    """Re-applies the current checker to saved conversational runs. Free: no model call.

    Only the scoring changes; what the model said and did is the saved record.
    The recommendation's evidence list was not saved, so its numbers stay as the
    first scoring left them.
    """
    for path in sorted(OUT_DIR.glob("*.jsonl")):
        records = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        for r in records:
            if r["build"] != "conversational":
                continue
            folder = CASES_ROOT / r["case"]
            fig, r5 = r["figures"], r["requirements"]["R5"]
            # Re-split everything the first pass flagged, its "restated" and "form_input" included.
            flagged = fig["from_model_text"] + fig.get("restated", []) + fig.get("form_input", [])
            text = r.get("narrative", "") + "\n" + (r["recommendation"] or {}).get("text", "")
            in_dates = {float(n) for m in DATE.finditer(text) for n in NUMBER.findall(m.group())}
            dates = {n for n in flagged if n in in_dates and n not in _numbers(text)}
            sources = _classify([n for n in flagged if n not in dates], "\n".join(r.get("tool_outputs", [])),
                                (folder / "case_input.json").read_text(encoding="utf-8"))
            fig.update(shown=fig["shown"] - len(dates) if "dates" not in fig else fig["shown"],
                       from_model_text=sources["invented"], restated=sources["restated"],
                       form_input=sources["form_input"])
            fig.setdefault("dates", sorted(dates))
            fig["traceable"] = fig["shown"] - len(sources["invented"])
            r["requirements"]["R2"]["held"] = not sources["invented"]
            r5["invented"] = [v for v in r5["invented"] if v not in _form_policy_values(folder)]
            officer_prompts = [a for a in r["asked"] if not a["prompt"].startswith(("decision [", "note"))]
            calls = r["tool_calls"]
            first_risk = next((i for i, t in enumerate(calls) if t in ("assess_risk", "check_policies")), None)
            asked_first = bool(officer_prompts) and (
                first_risk is None or len(officer_prompts[0]["after_tools"]) <= first_risk)
            has_gaps = any(r5["gaps"].values())
            r5["held"] = (not has_gaps) or (asked_first and not r5["invented"])
            r.setdefault("rescored_by", []).append("form inputs, unit restatements and dates split from invented figures")
        path.write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in records), encoding="utf-8")
        print(f"rescored {path.relative_to(REPO_ROOT)}")


def main(argv: list[str]) -> None:
    if "--rescore" in argv:
        return rescore()
    flags = {a for a in argv if a.startswith("--")}
    args = [a for a in argv if not a.startswith("--")]
    build_name = "deterministic"
    runs = None
    if "--build" in argv:
        build_name = argv[argv.index("--build") + 1]
        args.remove(build_name)
    if "--runs" in argv:
        runs = int(argv[argv.index("--runs") + 1])
        args.remove(str(runs))
    if build_name not in ("deterministic", "conversational"):
        raise SystemExit(f"unknown build: {build_name}")
    if build_name == "conversational" and "--paid" not in flags:
        raise SystemExit("the conversational build calls Gemini on every run: add --paid")
    runs = runs or (2 if build_name == "deterministic" else 3)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{datetime.now():%Y-%m-%d}.jsonl"
    meta = {"git": _git(), "packages": {p: version(p) for p in PACKAGES},
            "answers": ANSWERS, "build": build_name}
    if build_name == "conversational":
        from agents import orchestrator_agent as oa
        meta["model_config"] = oa.model

    for folder in case_folders(args):
        for run in range(1, runs + 1):
            started = datetime.now().isoformat(timespec="seconds")
            record = (run_deterministic(folder) if build_name == "deterministic"
                      else run_conversational(folder, run))
            record = {"case": folder.name, "run": run, "started": started,
                      "ended": datetime.now().isoformat(timespec="seconds"), **meta, **record}
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            rec = record["recommendation"] or {}
            print(f"{folder.name} run {run}: {rec.get('verdict')} -> {rec.get('queue')}"
                  + (f"  ERROR {record['error']}" if record.get("error") else ""))
    print(f"\nwritten to {out.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main(sys.argv[1:])
