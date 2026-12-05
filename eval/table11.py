"""Table 11 and its summary sentence, from the records `eval/two_builds.py` wrote.

    uv run python -m eval.table11

Writes `eval/runs/two_builds/table11.md` and prints it. Free: reads files only.
"""

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(__file__).resolve().parent / "runs" / "two_builds"
FIXTURE = REPO_ROOT / "Raw Files" / "sample_cases_v0_2_scenarios.json"
BUILDS = ("deterministic", "conversational")
REQS = ("R1", "R2", "R3", "R4", "R5", "R6")

# The generated cases' folders reuse S-numbers for their tracks. Relabelled so
# a reader cannot take G1 for the scenario set's S1.
GENERATED = re.compile(r"^C-2026-S(\d)-L(\d)$")
TRACKS = {"1": "G1", "2": "G2", "3": "G3", "4": "G4", "6": "G5", "7": "G6"}


def load() -> list[dict]:
    return [json.loads(line) for path in sorted(RUNS.glob("*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def rows() -> list[tuple[str, str, str]]:
    """(label, case id, expected outcome) in table order: S1–S5, then G1–G6."""
    out = []
    scenarios = json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]
    for sid, scenario in scenarios.items():
        for case in scenario["cases"]:
            # The fixture author's expectation, not the expert's: S5 has no
            # route, so its scenario text stands in.
            expected = case.get("expected_route") or case.get("scenario_text", "")
            out.append((f"{sid} {case.get('role', '')}".strip(), case["case_id"], expected))
    generated = sorted(p.name for p in (REPO_ROOT / "Raw Files").glob("C-2026-S*-L*"))
    for name in generated:
        track, level = GENERATED.match(name).groups()
        out.append((f"{TRACKS[track]}-L{level}", name, ""))
    return out


def cell(runs: list[dict], post_lending: bool, build: str) -> dict:
    if post_lending:
        why = ("not supported: the build has no monitoring" if build == "conversational"
               else "post-lending not run: no account-event file yet")
        return dict.fromkeys(("rec", "reqs", "early", "trace"), why if build else "")
    if not runs:
        return dict.fromkeys(("rec", "reqs", "early", "trace"), "not run")

    verdicts = Counter(
        f"{r['recommendation']['verdict']} → {r['recommendation']['queue']}" if r["recommendation"]
        else f"none (run stopped: {(r.get('error') or 'no recommendation').split(':')[0]})" for r in runs)
    rec = "; ".join(v if n == len(runs) else f"{v} ×{n}" for v, n in verdicts.items())

    failed = [f"{q} failed in {sum(1 for r in runs if r['requirements'][q]['held'] is False)}/{len(runs)}"
              for q in REQS if any(r["requirements"][q]["held"] is False for r in runs)]
    partial = [q for q in REQS if any(r["requirements"][q]["held"] == "partial" for r in runs)]
    held = len(REQS) - len({f.split()[0] for f in failed}) - len(partial)
    reqs = f"{held}/6 in every run" if not failed and not partial else (
        f"{held}/6; " + "; ".join(failed + [f"{q} partial" for q in partial]))

    early = sum(1 for r in runs if r["decided_without_analyst"])
    shown = sum(r["figures"]["shown"] for r in runs)
    traced = sum(r["figures"]["traceable"] for r in runs)
    return {"rec": rec, "reqs": reqs,
            "early": "no" if not early else f"yes ({early}/{len(runs)})",
            "trace": f"{traced / shown:.0%}" if shown else "no figures shown"}


def parity(det: list[dict], conv: list[dict]) -> tuple[int, int] | None:
    """Fewest of the 12 contract fields any conversational run matched, of 12."""
    if not det or not conv:
        return None
    ref = det[0]["contract"]
    return min(sum(r["contract"][k] == v for k, v in ref.items()) for r in conv), len(ref)


def main() -> None:
    records = load()
    by = defaultdict(list)
    for r in records:
        by[(r["case"], r["build"])].append(r)

    lines = [
        "| Case | Expected (fixture) | Build | Recommendation | R1–R6 held | Decision without analyst | Traceable figures | Field parity |",
        "|---|---|---|---|---|---|---|---|",
    ]
    stats = {"parity": [], "r1": [0, 0], "early": 0, "fig": {b: [0, 0] for b in BUILDS}, "repeat": []}
    for label, case, expected in rows():
        post = label.startswith("S5")
        det, conv = by[(case, "deterministic")], by[(case, "conversational")]
        p = None if post else parity(det, conv)
        for build, runs in (("deterministic", det), ("conversational", conv)):
            c = cell(runs, post, build)
            lines.append(f"| {label} `{case}` | {expected if build == 'deterministic' else ''} | {build} "
                         f"| {c['rec']} | {c['reqs']} | {c['early']} | {c['trace']} "
                         f"| {(f'{p[0]}/{p[1]}' if p else '—') if build == 'conversational' else ''} |")
        if post:
            continue
        if p:
            stats["parity"].append(p[0] == p[1])
        for r in conv:
            stats["r1"][0] += r["requirements"]["R1"]["held"] is True
            stats["r1"][1] += 1
            stats["early"] += r["decided_without_analyst"]
        for build, runs in (("deterministic", det), ("conversational", conv)):
            for r in runs:
                stats["fig"][build][0] += r["figures"]["traceable"]
                stats["fig"][build][1] += r["figures"]["shown"]
        if len(det) > 1:
            stats["repeat"].append(all(r["contract"] == det[0]["contract"] for r in det[1:]))

    pct = lambda b: (f"{stats['fig'][b][0] / stats['fig'][b][1]:.0%}" if stats["fig"][b][1] else "__")
    n_conv = stats["r1"][1]
    summary = (
        f"Field parity {sum(stats['parity']) if stats['parity'] else '__'} of "
        f"{len(stats['parity']) or '__'} cases; "
        f"R1 held in {stats['r1'][0] if n_conv else '__'} of {n_conv or '__'} conversational runs; "
        f"a decision was recorded without the analyst in {stats['early'] if n_conv else '__'} runs; "
        f"traceable figures {pct('deterministic')} and {pct('conversational')}."
    )
    how = {b: next((r["requirements"] for r in records if r["build"] == b), None) for b in BUILDS}
    legend = ["", "How each requirement is enforced:", "",
              "| Requirement | Deterministic | Conversational |", "|---|---|---|"]
    for q in REQS:
        legend.append(f"| {q} | " + " | ".join(
            how[b][q]["how"] if how[b] else "not run" for b in BUILDS) + " |")

    conv = [r for r in records if r["build"] == "conversational"]
    restated = [r for r in conv if r["figures"].get("restated")]
    restated_line = (f"The conversational build rewrote a tool figure in other units (0.6 as \"60%\", "
                     f"10,000,000,000 as \"100억\") in {len(restated)} of {len(conv)} runs; counted "
                     f"traceable, but it is arithmetic its prompt forbids." if conv else "")
    repeat = (f"Deterministic repeat runs identical on all 12 fields in "
              f"{sum(stats['repeat'])} of {len(stats['repeat'])} cases." if stats["repeat"] else "")
    text = "\n".join(["# Table 11", "", *lines, *legend, "", f"**Result:** {summary}", "", restated_line, "", repeat]) + "\n"
    (RUNS / "table11.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
