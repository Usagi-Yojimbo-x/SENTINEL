"""Parse a DART filing's own XML into the blocks the intake prompt reads.

DART serves every external-audit (외부감사) filing as structured markup, and the
PDF the web viewer renders is a lossy view of it. What the PDF throws away and
this keeps:

- `<THEAD>` column headers, so the current period (당기) and prior period (전기)
  are labelled instead of being inferred from which column a number sits in;
- `AUNIT="WON"` on the unit (단위) cell, so the scale is read rather than
  guessed;
- whole tables, so nothing splits at a page break and no data row gets promoted
  into a header slot the way `utils.table_to_md` does.

The output is deliberately the same shape `extract_from_pdf` produces — a text
string and a table string, each block headed `source:<file> page:<locator>` — so
nothing downstream of `run_intake` has to know which representation it got.

The one thing the XML does not have is pages: it carries 9 `<PGBRK>` markers
against the PDF's 32 pages. Provenance is a section locator instead, e.g.
`재 무 상 태 표/tbl:1` (the balance sheet) or
`주석/8. 우발채무와 약정사항/tbl:1` (note 8 of the notes, contingent liabilities
and commitments).
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .utils import row_to_md

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

# Cells that hold text. TE is a financial-statement entry (it also carries
# ACODE, DART's account code); TU is a cell bearing a unit attribute.
CELL_TAGS = ("TD", "TH", "TE", "TU")

# Numbered headings inside the notes (주석): "8. 우발채무와 약정사항", "가. ...".
NOTE_HEADING = re.compile(r"^(\d+|[가-힣])\s*\.\s*\S")

# AUNITVALUE is the multiplier DART records for a unit (단위) cell.
UNIT_BY_SCALE = {"1": "원", "1000": "천원", "10000": "만원", "1000000": "백만원"}
UNIT_IN_TEXT = re.compile(r"단위\s*[:：]\s*([^\s)）]+)")

# U+3000 IDEOGRAPHIC SPACE fills empty cells in financial tables; left alone it
# reads as content rather than as a blank.
BLANKS = "　\xa0"


@dataclass
class Block:
    """One text or table block, with where in the filing it came from."""

    locator: str
    kind: Literal["text", "table"]
    content: str
    unit: str | None = None


@dataclass
class _State:
    """Where the walk currently is in the document."""

    section: str = "문서"
    sub: str | None = None
    unit: str | None = None
    # tables seen so far per locator group, so each gets a stable index
    counts: dict[str, int] = field(default_factory=dict)

    def locator(self) -> str:
        return f"{self.section}/{self.sub}" if self.sub else self.section

    def next_table_locator(self) -> str:
        base = self.locator()
        self.counts[base] = self.counts.get(base, 0) + 1
        return f"{base}/tbl:{self.counts[base]}"


def text_of(element: ET.Element) -> str:
    """All text under an element, whitespace collapsed and blanks stripped."""
    # itertext, not .text: a <P> can wrap runs in <SPAN>, and .text would return
    # only the fragment before the first child.
    raw = "".join(element.itertext())
    for blank in BLANKS:
        raw = raw.replace(blank, " ")
    return " ".join(raw.split())


def cell_unit(element: ET.Element) -> str | None:
    """The 단위 a cell declares, from its attribute or its printed text."""
    if "AUNIT" not in element.attrib:
        return None

    scale = element.get("AUNITVALUE", "")
    if scale in UNIT_BY_SCALE:
        return UNIT_BY_SCALE[scale]

    # An unmapped scale still usually prints "(단위 : 천원)" in the cell itself.
    match = UNIT_IN_TEXT.search(text_of(element))
    return match.group(1) if match else None


def _span(cell: ET.Element, name: str) -> int:
    """A COLSPAN/ROWSPAN attribute as a count, defaulting to 1."""
    value = cell.get(name, "1")
    return int(value) if value.isdigit() and int(value) > 0 else 1


def expand_rows(rows: list[ET.Element]) -> list[list[str]]:
    """Expand COLSPAN and ROWSPAN into a rectangular grid.

    Both matter for reading a financial table. A header spanning two columns
    ("제 31 (당) 기") has to occupy both, or the values below it sit under the
    wrong fiscal year. A label spanning two rows ("현금및현금성자산") leaves the
    rows beneath it one cell short, which shifts every number in them one column
    left — so the current period (당기) gets read as the prior one (전기).
    """
    # column index -> [text, rows still to fill]
    carry: dict[int, list] = {}
    grid: list[list[str]] = []

    for row in rows:
        cells = [c for c in row if c.tag in CELL_TAGS]
        out: list[str] = []
        index, col = 0, 0

        # Keep going while cells remain, or a rowspan still owes this row a cell
        # at or after the current column.
        while index < len(cells) or any(c >= col for c in carry):
            if col in carry:
                text, remaining = carry[col]
                out.append(text)
                if remaining > 1:
                    carry[col] = [text, remaining - 1]
                else:
                    del carry[col]
                col += 1
                continue

            if index >= len(cells):
                # A gap before a later carried column: pad so alignment holds.
                out.append("")
                col += 1
                continue

            cell = cells[index]
            index += 1
            text = text_of(cell)
            rowspan = _span(cell, "ROWSPAN")
            for _ in range(_span(cell, "COLSPAN")):
                out.append(text)
                if rowspan > 1:
                    carry[col] = [text, rowspan - 1]
                col += 1

        grid.append(out)

    return grid


def table_md(table: ET.Element) -> str:
    """Render one <TABLE> as markdown, using <THEAD> when the filing declares one."""
    # Identity, not equality: two header rows can hold identical text.
    in_head = {id(r) for header in table.iter("THEAD") for r in header.iter("TR")}

    head_rows, body_rows = [], []
    for row in table.iter("TR"):
        (head_rows if id(row) in in_head else body_rows).append(row)

    # Expanded separately: a ROWSPAN does not cross the THEAD/TBODY boundary,
    # and carrying one across would leak a header into the first body row.
    head, body = expand_rows(head_rows), expand_rows(body_rows)

    lines = []
    if head:
        lines += [row_to_md(r) for r in head]
        # The separator is what makes the rows above read as headers. Width comes
        # from the widest header row, since COLSPAN expansion can leave a short
        # top row above a fully expanded one.
        lines.append("|" + "---|" * max(len(r) for r in head))

    lines += [row_to_md(r) for r in body]
    return "\n".join(lines)


def parse_filing(path: Path) -> list[Block]:
    """Walk a filing's XML into ordered text and table blocks.

    Args:
        path: the XML written by `dart.fetch_filing_xml`.
    Returns:
        Every block in document order, each tagged with its section locator.
    """
    root = ET.parse(path).getroot()
    state = _State()
    blocks: list[Block] = []
    _walk(root, state, blocks)
    return blocks


def _walk(element: ET.Element, state: _State, blocks: list[Block]) -> None:
    """Recurse in document order, treating a <TABLE> as one unit."""
    for child in element:
        tag = child.tag

        if tag == "TITLE":
            # A new section resets the note sub-heading and the unit: the unit
            # (단위) is declared per statement, and carrying one across sections
            # would silently mislabel the next table's scale.
            state.section = text_of(child) or state.section
            state.sub = None
            state.unit = None

        elif tag == "P":
            text = text_of(child)
            if not text:
                continue
            # The notes (주석) are a single TITLE covering every note, so
            # without this the guarantee, collateral, and exposure tables would
            # all report the same locator.
            if NOTE_HEADING.match(text):
                state.sub = text
            blocks.append(Block(locator=state.locator(), kind="text", content=text))

        elif tag == "TABLE":
            # A unit (단위) usually sits in a small table above the statement
            # it labels, so record it as state and let following tables inherit
            # it.
            for cell in child.iter():
                unit = cell_unit(cell) if cell.tag in CELL_TAGS else None
                if unit:
                    state.unit = unit

            content = table_md(child)
            if content:
                blocks.append(
                    Block(
                        locator=state.next_table_locator(),
                        kind="table",
                        content=content,
                        unit=state.unit,
                    )
                )
            # Do not descend: the rows are already rendered.

        else:
            _walk(child, state, blocks)


def blocks_to_md(blocks: list[Block], source: str) -> tuple[str, str]:
    """Join blocks into the two strings the prompt takes.

    Mirrors `utils.pages_to_md` / `entries_to_md`, with the section locator in
    the `page:` slot — `LineItem.page` is already a string, so the schema is
    unchanged and the model's instruction to copy the header verbatim still holds.
    """

    def header(block: Block) -> str:
        # The unit rides on the header because it is declared in a separate cell
        # from the numbers it scales, and only the header travels with both.
        unit = f" unit:{block.unit}" if block.unit else ""
        return f"source:{source} page:{block.locator}{unit}"

    def joined(kind: str) -> str:
        return "\n\n".join(
            f"{header(b)}\n{b.content}" for b in blocks if b.kind == kind
        )

    return joined("text"), joined("table")


if __name__ == "__main__":
    from .dart import FILING_CACHE_DIR
    from .inventory import RAW_DIR

    # Filings live in the case folder they belong to. FILING_CACHE_DIR is only
    # where an unrouted download lands, so it is read second and stays empty
    # once every company names its case in case_input.json.
    filings = sorted(RAW_DIR.glob("*/*.xml")) + sorted(FILING_CACHE_DIR.glob("*.xml"))
    if not filings:
        raise SystemExit(f"no filing XML under {RAW_DIR} or {FILING_CACHE_DIR}")

    for xml in filings:
        blocks = parse_filing(xml)
        tables = [b for b in blocks if b.kind == "table"]
        print(f"\n=== {xml.parent.name}/{xml.name}: {len(blocks)} blocks, {len(tables)} tables")
        for block in tables[:6]:
            unit = f" (단위 {block.unit})" if block.unit else ""
            print(f"  {block.locator}{unit}")
