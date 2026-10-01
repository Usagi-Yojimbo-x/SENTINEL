"""Stage 3 — the deterministic knock-out filters. Free, no model.

Returns findings; never halts or routes (§13). The 업종 screen is stage 3's
other half and lives in `industry.py`, which bills.
"""

from ..confidence import Evidence
from ..schema import CreditCase

# TBD-E03, answered by the bank 2026-09-07. Indexed, not `.get` — a purpose
# with no cap must fail a test, not silently pass every tenor.
TENOR_MAX_MONTHS: dict[str, int] = {
    "Working Capital Revolving": 12,
    "Working Capital Amortising": 36,
    "Facility": 120,
}

# "5 with justification" — a distinct failure, not a pass. Nothing here accepts
# a justification (§13).
JUSTIFIED_MAX_MONTHS: dict[str, int] = {
    "Working Capital Amortising": 60,
}

# Not encoded: "annually renewable" is a renewal event, not a tenor bound, and
# a facility's grace period needs a field the schema lacks.


def check_tenor(case: CreditCase) -> Evidence:
    """V-03 against the maximum tenor for its purpose — TBD-E03."""
    purpose = case.application.purpose
    months = case.application.tenor_months
    cap = TENOR_MAX_MONTHS[purpose]

    if months <= cap:
        return Evidence(
            name="tenor_max",
            status="pass",
            detail=f"{months} months, within the {cap}-month cap for {purpose}",
        )

    justified = JUSTIFIED_MAX_MONTHS.get(purpose)
    if justified is None:
        return Evidence(
            name="tenor_max",
            status="fail",
            detail=f"{months} months exceeds the {cap}-month cap for {purpose}",
        )
    if months <= justified:
        return Evidence(
            name="tenor_max",
            status="fail",
            detail=f"{months} months exceeds {cap} for {purpose}; allowed to "
            f"{justified} only with written justification",
        )
    return Evidence(
        name="tenor_max",
        status="fail",
        detail=f"{months} months exceeds the {justified}-month ceiling for "
        f"{purpose}, which no justification lifts",
    )
