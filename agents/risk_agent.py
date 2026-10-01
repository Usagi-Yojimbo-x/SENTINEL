"""Risk assessment — stages 4 and 5.

Stage 4: V-26 recognized collateral, V-27 limit headroom. Both read bank policy.
Stage 5: the policy thresholds, as named flags.

Stage 5 also owes a recommendation and a routing reason. Neither is built —
both are decisions (§13).
"""

from .confidence import Evidence
from .schema import CreditCase, Derived, DerivedCollateral, DerivedLimit
from .tools.policy import check_policy
from .tools.ratios import derive_risk


def assess(case: CreditCase) -> tuple[DerivedCollateral, DerivedLimit]:
    """Stage 4: the two L4 variables. `orchestrator` assembles them into `Derived`."""
    return derive_risk(case)


def check(case: CreditCase, derived: Derived) -> list[Evidence]:
    """Stage 5: every policy threshold, as flags.

    Takes the assembled `Derived`, not this agent's half — the thresholds read
    across both layers.
    """
    return check_policy(case, derived)
