"""Financial statements (재무제표) read straight out of a DART filing's own
account codes — no model call.

DART tags every financial-statement row with `ACODE`, its own account key, and
the codes are stable: total assets (자산총계) is 11500000010000 in the FY2023,
FY2024, and FY2025 filings alike. Anything a ratio divides can therefore be
looked up rather than read, which removes both the cost and the failure mode of
asking a model to recognise a Korean account label.

What this does not read is the notes (주석). Those tables carry the sentinel
ACODE 99999999999999 — collateral (담보), contingent liabilities (우발채무), and
payment guarantees (지급보증) are prose, and `processing_agent` still sends them
to a model. This module owns the numbers; the notes stay language.

Two things it refuses to infer:

- **Which column is the current period (당기).** Taken from the expanded
  `<THEAD>`, never from column position. A COLSPAN of 2 over "제 33 (당) 기"
  means the fiscal year label sits two columns wide, and reading position
  instead would put the prior period's (전기) numbers in the current period's
  fiscal year.
- **The filing date.** It comes from the receipt number (접수번호) in the
  filename, not from `<SUMMARY>` — the FY2023 filing carries 20240701 in SUMMARY
  but was received 20240715, and merging filings sorts on this date, so a wrong
  one lets an original supersede its own amendment (정정).
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .dart_xml import CELL_TAGS, UNIT_IN_TEXT, expand_rows, text_of
from .schema import BalanceSheet, Exposure, Financials, IncomeStatement, LineItem, StatementSet

# Statement sections this module reads, by their printed TITLE with whitespace
# collapsed out. A filing prints them spaced ("재 무 상 태 표").
BALANCE_SHEET = "재무상태표"
INCOME_STATEMENT = "손익계산서"

# DART's "this row has no account code" sentinel — company-invented lines such
# as 분양공사매출원가 (cost of sales on pre-sold construction) carry it, and it
# must never match a field.
NO_ACODE = "99999999999999"

# field -> ACODE, per statement. Observed identical across three filing years.
BALANCE_SHEET_ACODES = {
    "total_assets": "11500000010000",  # 자산총계
    "current_assets": "11200000040000",  # Ⅰ.유동자산
    "noncurrent_assets": "11400000050000",  # Ⅱ.비유동자산
    "total_liabilities": "11800000010000",  # 부채총계
    "current_liabilities": "11600000050000",  # Ⅰ.유동부채
    "noncurrent_liabilities": "11700000040000",  # Ⅱ.비유동부채
    "total_equity": "11890000010000",  # 자본총계
    "cash": "11110000040000",  # 현금및현금성자산
    "inventory": "11140000040000",  # 재고자산
    "short_term_borrowings": "11513000010000",  # 단기차입금
    "trade_payables": "11511000010000",  # 매입채무
}

INCOME_STATEMENT_ACODES = {
    "revenue": "12100000010000",  # Ⅰ.매출액
    "cost_of_sales": "12200000010000",  # Ⅱ.매출원가
    "gross_profit": "12300000010000",  # Ⅲ.매출총이익(손실)
    "sga": "12400000010000",  # Ⅳ.판매비와관리비
    "operating_income": "12500000010000",  # Ⅴ.영업이익(손실)
    "interest_expense": "12611000010000",  # 이자비용
    "pretax_income": "12800000040000",  # Ⅷ.법인세차감전순이익(손실)
    "net_income": "12900000010000",  # Ⅹ.당기순이익(손실)
}

LONG_TERM_BORROWINGS_ACODE = "11621000010000"  # 장기차입금

# Fields no filing read so far has printed, so no ACODE has been observed for
# them. Matched on the label instead — but only within the statement table the
# field belongs to, never across the document: trade payables (매입채무) also
# appears in the cash-flow statement (현금흐름표) as 매입채무의증가(감소), its
# period movement, and a document-wide label scan picks that up as a balance.
LABEL_FALLBACKS = {
    "trade_receivables": re.compile(r"매출채권"),
    "current_portion_ltd": re.compile(r"유동성장기"),
}

# "제 33 기 2025년 12월 31일 현재" — the period number (기수) and the calendar
# year it closed in.
PERIOD_YEAR = re.compile(r"제\s*(\d+)\s*\(?[당전]?\)?\s*기[^0-9]{0,12}(\d{4})\s*년")
# A column header naming a period number (기수): "제 33 (당) 기".
PERIOD_HEADER = re.compile(r"제\s*(\d+)\s*\(?[당전]?\)?\s*기")
# The receipt number (접수번호) as `dart.filing_filename` writes it: 14 digits,
# YYYYMMDD + sequence.
RCEPT_NO = re.compile(r"(\d{14})(?:\D|$)")


@dataclass
class FilingFacts:
    """Everything one filing states that can be read without a model."""

    corp_name: str
    filing_date: str
    financials: Financials
    exposure: Exposure


def parse_amount(text: str) -> int | None:
    """One statement cell as an integer 원 amount, or None when it holds no number.

    A number in parentheses is negative. Dropping that sign breaks assets =
    liabilities + equity (자산 = 부채 + 자본), and a net loss (당기순손실) read as
    a profit inverts every downstream judgement.
    """
    cleaned = text.strip().replace(",", "").replace("△", "-").replace("▲", "-")
    if not cleaned or cleaned in ("-", "–", "—"):
        # A dash is the filing writing "nil", which is a printed zero.
        return 0 if cleaned in ("-", "–", "—") else None

    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1]

    if not re.fullmatch(r"-?\d+", cleaned):
        return None

    value = int(cleaned)
    return -value if negative else value


def filing_date_from_name(path: Path) -> str:
    """The receipt date (접수일) out of the receipt number (접수번호) in a
    filing's filename, as YYYY-MM-DD.

    Raises when the name carries no receipt number: `merge_statements` orders
    filings by this date so an amendment (정정) supersedes its original, and a
    guessed date would
    silently reverse that.
    """
    match = RCEPT_NO.search(path.stem)
    if match is None:
        raise ValueError(
            f"no 접수번호 in {path.name!r}; filing_date cannot be established"
        )

    rcept = match.group(1)
    return f"{rcept[:4]}-{rcept[4:6]}-{rcept[6:8]}"


def _norm(text: str) -> str:
    """Collapse every space out, so "재 무 상 태 표" matches "재무상태표"."""
    return re.sub(r"[\s　\xa0]+", "", text)


def _statement_tables(root: ET.Element) -> dict[str, list[tuple[str, ET.Element]]]:
    """Every TABLE under each statement section, with its locator.

    Locators match `dart_xml.parse_filing`'s — section title, then `tbl:N`
    counting from one — so a value read here cites the same `page` a value read
    by the model would.
    """
    found: dict[str, list[tuple[str, ET.Element]]] = {}
    section, counts = "문서", {}

    def walk(element: ET.Element) -> None:
        nonlocal section
        for child in element:
            if child.tag == "TITLE":
                section = text_of(child) or section
            elif child.tag == "TABLE":
                counts[section] = counts.get(section, 0) + 1
                key = _norm(section)
                if key in (BALANCE_SHEET, INCOME_STATEMENT):
                    locator = f"{section}/tbl:{counts[section]}"
                    found.setdefault(key, []).append((locator, child))
            else:
                walk(child)

    walk(root)
    return found


def _fiscal_years(tables: list[tuple[str, ET.Element]]) -> dict[str, int]:
    """기수 -> calendar year, from the period line printed above the statement."""
    years: dict[str, int] = {}
    for _, table in tables:
        for period, year in PERIOD_YEAR.findall(text_of(table)):
            years[period] = int(year)
    return years


def _unit(tables: list[tuple[str, ET.Element]]) -> str | None:
    """The unit (단위) the statement declares, e.g. 원 from "(단위 : 원)"."""
    for _, table in tables:
        match = UNIT_IN_TEXT.search(text_of(table))
        if match:
            return match.group(1)
    return None


def _rows(table: ET.Element) -> tuple[list[str], list[tuple[str | None, list[str]]]]:
    """One table as (expanded header row, [(ACODE, expanded cells)]).

    Header and body are expanded separately for the same reason `table_md` does
    it: a ROWSPAN must not carry a header cell down into the first data row.
    """
    in_head = {id(r) for head in table.iter("THEAD") for r in head.iter("TR")}
    head_rows = [r for r in table.iter("TR") if id(r) in in_head]
    body_rows = [r for r in table.iter("TR") if id(r) not in in_head]

    head = expand_rows(head_rows)
    # The widest header row is the one that survived COLSPAN expansion into one
    # column per fiscal year; a narrower row above it labels nothing.
    header = max(head, key=len) if head else []

    body = []
    for row, cells in zip(body_rows, expand_rows(body_rows)):
        acode = next(
            (c.get("ACODE") for c in row if c.tag in CELL_TAGS and c.get("ACODE")), None
        )
        body.append((acode, cells))

    return header, body


def _columns_by_period(header: list[str]) -> dict[str, list[int]]:
    """Column indices belonging to each 기수, read off the expanded header."""
    columns: dict[str, list[int]] = {}
    for index, cell in enumerate(header):
        match = PERIOD_HEADER.search(cell)
        if match:
            columns.setdefault(match.group(1), []).append(index)
    return columns


def _amount(cells: list[str], indices: list[int]) -> int | None:
    """The one amount a row states for a fiscal year, across its columns.

    A statement splits each year over a detail column and a subtotal column, and
    fills exactly one of them per row, so the first parseable cell is the value.
    """
    for index in indices:
        if index < len(cells):
            value = parse_amount(cells[index])
            if value is not None:
                return value
    return None


def _read_section(
    tables: list[tuple[str, ET.Element]],
    acodes: dict[str, str],
    extra: dict[str, re.Pattern] | None = None,
) -> dict[int, dict[str, LineItem]]:
    """Every mapped field of one statement, per fiscal year.

    Returns {fy: {field: LineItem}} with `value`/`fy` filled; `unit`, `source`
    and `page` are attached by the caller, which knows the file.
    """
    years = _fiscal_years(tables)
    extra = extra or {}
    out: dict[int, dict[str, LineItem]] = {}

    for locator, table in tables:
        header, body = _rows(table)
        columns = _columns_by_period(header)
        if not columns:
            continue

        by_acode = {code: field for field, code in acodes.items()}
        for acode, cells in body:
            label = _norm(cells[0]) if cells else ""

            field = by_acode.get(acode) if acode and acode != NO_ACODE else None
            if field is None:
                field = next(
                    (name for name, rx in extra.items() if rx.search(label)), None
                )
            if field is None:
                continue

            for period, indices in columns.items():
                fy = years.get(period)
                value = _amount(cells, indices)
                if fy is None or value is None:
                    continue
                # First writer wins: a statement lists each account once, and a
                # later notes (주석) table repeating the label must not
                # overwrite it.
                out.setdefault(fy, {}).setdefault(
                    field, LineItem(value=value, unit="원", source="", page=locator, fy=fy)
                )

    return out


def read_filing(path: Path) -> FilingFacts:
    """Read one DART audit report (감사보고서) XML's statements — no model call.

    Args:
        path: the XML written by `dart.fetch_filing_xml`.
    Returns:
        FilingFacts — corp_name, filing_date, both statements per fiscal year,
        and the borrowing lines that make up existing exposure (기존 여신).
    """
    root = ET.parse(path).getroot()
    tables = _statement_tables(root)

    bs_tables = tables.get(BALANCE_SHEET, [])
    is_tables = tables.get(INCOME_STATEMENT, [])

    balance = _read_section(
        bs_tables,
        {**BALANCE_SHEET_ACODES, "long_term_borrowings": LONG_TERM_BORROWINGS_ACODE},
        {k: v for k, v in LABEL_FALLBACKS.items()},
    )
    income = _read_section(is_tables, INCOME_STATEMENT_ACODES)

    bs_unit = _unit(bs_tables) or "원"
    is_unit = _unit(is_tables) or "원"

    def stamp(items: dict[str, LineItem], unit: str) -> dict[str, LineItem]:
        return {
            field: item.model_copy(update={"unit": unit, "source": path.name})
            for field, item in items.items()
        }

    statements = []
    for fy in sorted(set(balance) | set(income), reverse=True):
        bs_fields = stamp(balance.get(fy, {}), bs_unit)
        is_fields = stamp(income.get(fy, {}), is_unit)
        statements.append(
            StatementSet(
                fy=fy,
                balance_sheet=BalanceSheet(
                    **{f: bs_fields.get(f) for f in BalanceSheet.model_fields}
                ),
                income_statement=IncomeStatement(
                    **{f: is_fields.get(f) for f in IncomeStatement.model_fields}
                ),
            )
        )

    # Exposure is a period-end (당기말) fact, so it comes from the newest
    # fiscal year only.
    newest = stamp(balance.get(max(balance), {}), bs_unit) if balance else {}
    exposure = Exposure(
        short_term_borrowings=newest.get("short_term_borrowings"),
        long_term_borrowings=newest.get("long_term_borrowings"),
        current_portion_ltd=newest.get("current_portion_ltd"),
        # No audit report (감사보고서) prints a borrowings total;
        # `case.total_exposure` sums it.
        existing_total=None,
    )

    return FilingFacts(
        corp_name=text_of(next(root.iter("COMPANY-NAME"))),
        filing_date=filing_date_from_name(path),
        financials=Financials(statements=statements),
        exposure=exposure,
    )


if __name__ == "__main__":
    from .inventory import RAW_DIR

    for xml in sorted(RAW_DIR.glob("*/*.xml")):
        facts = read_filing(xml)
        print(f"\n=== {xml.name}")
        print(f"    {facts.corp_name}  filed {facts.filing_date}")
        for statement in facts.financials.statements:
            bs, income = statement.balance_sheet, statement.income_statement
            filled = sum(
                1
                for model in (bs, income)
                for value in model.model_dump().values()
                if value is not None
            )
            print(f"    FY{statement.fy}: {filled} fields")
            for name in ("total_assets", "total_liabilities", "total_equity"):
                item = getattr(bs, name)
                print(f"      {name:22} {item.value:>20,}" if item else f"      {name:22} —")
            for name in ("revenue", "operating_income", "interest_expense"):
                item = getattr(income, name)
                print(f"      {name:22} {item.value:>20,}" if item else f"      {name:22} —")
