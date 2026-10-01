"""Tests for agents/utils.py.

`row_to_md` and `table_to_md` are pure functions — list of lists in, string out.
No PDF, no kernel, no API call, so most of this runs in milliseconds and costs
nothing.
"""

import unicodedata
from pathlib import Path

import pytest

from archived.pdf_tools import (
    extract_pdf_tables,
    extract_pdf_text,
    row_to_md,
    table_to_md,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def audit_report() -> Path | None:
    """The 이앤케이 filing, matched NFC-insensitively (disk names are NFD)."""
    for path in (REPO_ROOT / "Raw Files").glob("*.pdf"):
        if "감사보고서" in unicodedata.normalize("NFC", path.name):
            return path
    return None


def split_at_separator(md: str) -> tuple[list[str], list[str]]:
    """(header lines, body lines) either side of the markdown separator."""
    lines = md.split("\n")
    sep = next(i for i, line in enumerate(lines) if line.startswith("|---"))
    return lines[:sep], lines[sep + 1 :]


# --- row_to_md ---------------------------------------------------------------
def test_row_renders_pipe_delimited():
    assert row_to_md(["자산총계", "18,695,212,783"]) == "| 자산총계 | 18,695,212,783 |"


def test_row_treats_none_as_an_empty_cell():
    assert row_to_md(["자산총계", None]) == "| 자산총계 |  |"


def test_row_flattens_embedded_newlines():
    # 38 cells in the 이앤케이 filing contain a newline; none may split the row.
    assert "\n" not in row_to_md(["처분예정일:\n2026년 3월 31일", "x"])


# --- table_to_md: behaviour that already holds -------------------------------


def test_real_header_row_stays_in_the_header():
    header, body = split_at_separator(
        table_to_md(
            [
                ["과 목", "제 10(당) 기"],
                ["자산총계", "18,695,212,783"],
            ]
        )
    )
    assert header == ["| 과 목 | 제 10(당) 기 |"]
    assert body == ["| 자산총계 | 18,695,212,783 |"]


def test_separator_matches_column_count():
    assert "|---|---|---|" in table_to_md([["a", "b", "c"], ["1", "2", "3"]])


def test_no_row_is_dropped():
    rows = [["a", "1"], ["b", "2"], ["c", "3"]]
    md = table_to_md(rows)
    for label, _ in rows:
        assert f"| {label} |" in md


# --- the page-break bug ------------------------------------------------------
# Expected to FAIL until table_to_md stops assuming table[0] is a header.
#
# It asserts a property, not a format: every input row must land in the body.
# That holds whether the fix emits an empty header or carries the real one
# forward from the previous page — so the test doesn't prejudge the design.


def test_continuation_table_keeps_every_row_in_the_body():
    # pdfplumber page 9: 재무상태표 continues, so row 0 is data, not a header.
    _, body = split_at_separator(
        table_to_md(
            [
                ["미지급비용(주석6)", "10,651,219"],
                ["Ⅱ. 비유동부채", "1,486,925,300"],
                ["부 채 총 계", "10,494,209,812"],
            ]
        )
    )
    joined = "\n".join(body)
    assert "미지급비용(주석6)" in joined, "a data row was promoted into the header"
    assert "Ⅱ. 비유동부채" in joined
    assert "부 채 총 계" in joined


# --- latent bugs, decision not yet made --------------------------------------
# xfail(strict=True) means "fails today, on purpose". When you fix one, pytest
# reports XPASS and the suite goes red — that's the reminder to delete the marker.


@pytest.mark.xfail(strict=True, reason="table[0] raises IndexError on an empty table")
def test_empty_table_does_not_crash():
    assert table_to_md([]) == ""


@pytest.mark.xfail(strict=True, reason="a '|' inside a cell inflates the pipe count")
def test_cell_containing_a_pipe_survives():
    md = table_to_md([["a|b", "c"], ["d", "e"]])
    assert "a|b" in md or r"a\|b" in md


def test_ragged_rows_raise():
    # Documents CURRENT behaviour: one malformed table kills a whole batch run.
    # If you decide to pad short rows instead, change this test alongside the fix.
    with pytest.raises(ValueError, match="column count mismatch"):
        table_to_md([["a", "b"], ["c"]])


# --- smoke tests over the real filing (slower: opens the PDF) ----------------


def test_extract_pdf_text():
    pdf = audit_report()
    if pdf is None:
        pytest.skip("audit report not present in Raw Files/")

    text = extract_pdf_text(pdf)
    assert isinstance(text, str) and text.strip(), "no text layer extracted"
    assert "재무상태표" in text
    assert "18,695,212,783" in text, "자산총계 missing from the text layer"


def test_extract_pdf_tables():
    pdf = audit_report()
    if pdf is None:
        pytest.skip("audit report not present in Raw Files/")

    entries = extract_pdf_tables(pdf)
    assert entries, "no tables extracted"
    assert all({"page", "table"} <= entry.keys() for entry in entries)

    page_8 = [e for e in entries if e["page"] == 8]
    assert page_8, "no table on pdfplumber page 8 (재무상태표)"
    assert "18,695,212,783" in page_8[0]["table"], "자산총계 missing from page 8"
