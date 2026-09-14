"""Credit evaluation — consumes a CreditCase, produces derived variables.

The handoff from intake is a Pydantic model, not a file: `evaluate` takes a
`CreditCase` and returns `Derived`. That keeps it a pure function — no I/O, no
model call, nothing to mock — so a case assembled offline from `eval/runs/`
drives it exactly like a live one.

This module never builds a case. It does not know where one comes from, which is
why importing it costs nothing: reaching for `process` here would pull the
whole extraction stack — LangChain, pdfplumber, the DART client — into a module
that only divides numbers. `orchestrator.py` owns the direction instead.

The arithmetic lives in `ratios.py`, which already owns financial computation
over normalized line items.

This produces variables, not a rating and not a decision. The grade belongs to
the CRS — the bank's own obligor model, which the form carries verbatim and
nothing here reimplements — and `orchestrator.py` composes the two. Deriving
a grade from these ratios would rebuild a model whose governance sits
elsewhere.
"""

from .ratios import derive
from .schema import CreditCase, Derived


def evaluate(case: CreditCase) -> Derived:
    """Compute every derived variable for one case — L2 and L4."""
    return derive(case)

