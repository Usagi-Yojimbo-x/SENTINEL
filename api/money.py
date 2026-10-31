"""Reading a 원 amount a person typed.

A lending limit (여신한도) is ten or eleven digits, and a mistyped zero is an
order of magnitude — 5,000,000,000원 and 500,000,000원 differ by one keystroke
and by a factor of ten. The cure is not a better text box: it is to let the
figure be entered in the unit it is spoken in. Korean credit figures are read in
억 (100,000,000원), so "50억" is both shorter to type and impossible to misread.

Nothing here guesses. An amount that cannot be read raises, because a cap parsed
to the wrong magnitude is precisely the mistake this module exists to prevent,
and silently accepting it would be worse than refusing it.
"""

import re

MULTIPLIER = {
    "원": 1,
    "만": 10_000,          # 만원
    "억": 100_000_000,     # 억원
}

# Digits, with optional thousands separators and an optional decimal part, so
# "50", "1,250" and "12.5" all read. The unit is handled separately: a suffix
# typed into the box wins over the dropdown, because someone who typed "50억"
# meant 억 whatever the dropdown happened to be showing.
NUMBER = re.compile(r"^\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(원|만|억)?\s*$")


def parse_won(raw: str, unit: str = "원") -> int | None:
    """One typed amount as whole 원. Blank reads as blank, never as zero.

    Args:
        raw: what the analyst typed — "5,000,000,000", "50억", "50".
        unit: the unit selected beside the box, used when none was typed.

    Returns:
        The amount in 원, or None when the field was left empty. A blank cap
        abstains its own headroom rather than defaulting to something
        permissive, so blank has to survive as blank.

    Raises:
        ValueError: when the text is not a number, or carries a unit this does
            not know. Naming the problem is the point — the alternative is a
            limit that is wrong by a factor of ten and looks fine.
    """
    if raw is None or not raw.strip():
        return None

    match = NUMBER.match(raw)
    if not match:
        raise ValueError(
            f"“{raw.strip()}” is not an amount. Enter digits, optionally with "
            "commas, and optionally ending 억 or 만 — for example 50억, "
            "5,000,000,000, or 5000000000."
        )

    digits, typed_unit = match.groups()
    chosen = typed_unit or unit
    if chosen not in MULTIPLIER:
        # Reached when the unit arrives mangled — a form body decoded with the
        # wrong charset turns 억 into mojibake. Refusing names the problem; a
        # KeyError five frames down does not.
        raise ValueError(
            f"“{chosen}” is not a unit this understands — use 원, 만 or 억"
        )
    scale = MULTIPLIER[chosen]
    value = float(digits.replace(",", "")) * scale

    if value < 0:
        raise ValueError("an amount cannot be negative")
    return int(round(value))


def parse_ratio(raw: str) -> float | None:
    """A recognition ratio (담보인정비율) as a fraction. "60%" and "0.6" both read.

    A ratio above 1.0 is refused rather than clamped: recognising more than the
    asset was appraised at is not a haircut, and a typo of 6 for 0.6 should stop
    rather than quietly become 100%.
    """
    if raw is None or not raw.strip():
        return None

    text = raw.strip()
    percent = text.endswith("%")
    try:
        value = float(text.rstrip("%").strip())
    except ValueError:
        raise ValueError(f"“{text}” is not a ratio — enter 0.60 or 60%") from None

    if percent:
        value /= 100
    if not 0 <= value <= 1:
        raise ValueError(
            f"“{text}” is not between 0 and 1 — a recognition ratio "
            "(담보인정비율) is a haircut, so it cannot exceed the appraised value"
        )
    return value
