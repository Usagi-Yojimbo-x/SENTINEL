"""DART OpenAPI client — find and download audit report (감사보고서) filings.

Free: a DART key costs nothing and none of this is an LLM call, so unlike the
extraction path there is no reason to cache against spend. The one thing worth
caching is the corp-code table — 3.6 MB listing every company in Korea, needed
before any other call because DART keys on its own 8-digit code, not on name or
business registration number (사업자등록번호).

The financial-information (재무정보) endpoints (`fnlttSinglAcnt` and friends)
cover periodic reports (정기보고서) from listed companies (상장법인) only. Both
companies in this project are unlisted (비상장) but subject to external audit
(외부감사 대상), for which those return `013 조회된 데이타가 없습니다` — so the
numbers have to come out of the document itself, which is what the intake agent
is for.
"""

import io
import json
import os
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

from .schema import CorpProfile

load_dotenv()

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DART_CACHE_DIR = REPO_ROOT / "cache" / "dart"
CORP_CODE_PATH = DART_CACHE_DIR / "CORPCODE.xml"
# Filings downloaded outside a case folder land here.
FILING_CACHE_DIR = DART_CACHE_DIR / "filings"

BASE = "https://opendart.fss.or.kr/api"

# Disclosure-type (공시유형) codes for `pblntf_ty`. F is where an audit report
# (감사보고서) is filed; the rest are here so a caller can widen the search
# without going back to the docs.
PBLNTF_TY = {
    "A": "정기공시",
    "B": "주요사항보고",
    "C": "발행공시",
    "D": "지분공시",
    "E": "기타공시",
    "F": "외부감사관련",
    "G": "펀드공시",
    "H": "자산유동화",
    "I": "거래소공시",
    "J": "공정위공시",
}

# DART reports failure in the body with HTTP 200, so status has to be checked.
# 013 is "no rows matched", which is an empty result rather than an error.
OK = "000"
NO_DATA = "013"

# Seconds between consecutive downloads in a batch.
REQUEST_DELAY = 1.0


class CorpRecord(BaseModel):
    """One row of DART's corp-code table."""

    corp_code: str  # the 8-digit key every other endpoint takes
    corp_name: str
    stock_code: str | None  # blank for an unlisted (비상장) company
    modify_date: str

    @property
    def is_listed(self) -> bool:
        return bool(self.stock_code and self.stock_code.strip())


class Filing(BaseModel):
    """One disclosure returned by 공시검색."""

    corp_code: str
    corp_name: str
    rcept_no: str  # receipt number, the key for downloading
    rcept_dt: str  # YYYYMMDD
    report_nm: str


def _api_key() -> str:
    key = os.environ.get("DART_API_KEY")
    if not key:
        raise RuntimeError("DART_API_KEY is not set; add it to .env")
    return key


def _get(path: str, **params) -> bytes:
    """GET one endpoint with the key attached."""
    params["crtfc_key"] = _api_key()
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def _get_json(path: str, **params) -> dict:
    """GET a JSON endpoint, raising on any status DART reports as an error."""
    payload = json.loads(_get(path, **params))

    status = payload.get("status")
    if status not in (OK, NO_DATA):
        raise RuntimeError(f"DART {path} failed: {status} {payload.get('message')}")

    return payload


def fetch_corp_codes(refresh: bool = False) -> Path:
    """Download and cache DART's corp-code table.

    Args:
        refresh: re-download even when the cached copy exists.
    Returns:
        Path to the cached CORPCODE.xml.
    """
    if CORP_CODE_PATH.exists() and not refresh:
        return CORP_CODE_PATH

    raw = _get("corpCode.xml")
    # An error here comes back as XML, not a ZIP, so check the magic bytes
    # rather than letting zipfile raise something unreadable.
    if raw[:2] != b"PK":
        raise RuntimeError(f"corpCode.xml did not return a ZIP: {raw[:200]!r}")

    DART_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CORP_CODE_PATH.write_bytes(zipfile.ZipFile(io.BytesIO(raw)).read("CORPCODE.xml"))
    return CORP_CODE_PATH


def find_corp(name: str, exact: bool = True) -> list[CorpRecord]:
    """Look up companies by name.

    Args:
        name: company name (회사명) as registered with DART, without the
            주식회사 prefix.
        exact: match the whole name. Substring matching is noisy — "이앤케이"
            appears inside 39 other company names.
    Returns:
        Every matching record, in table order.
    """
    root = ET.parse(fetch_corp_codes()).getroot()

    matches = []
    for entry in root.iter("list"):
        corp_name = (entry.findtext("corp_name") or "").strip()
        hit = corp_name == name if exact else name in corp_name
        if not hit:
            continue
        matches.append(
            CorpRecord(
                corp_code=entry.findtext("corp_code") or "",
                corp_name=corp_name,
                stock_code=(entry.findtext("stock_code") or "").strip() or None,
                modify_date=entry.findtext("modify_date") or "",
            )
        )

    return matches


# CORPCODE.xml stores the bare trade name ("이앤케이") while filings and
# company.json both write it out ("주식회사 이앤케이"), so a name coming from an
# extracted document never matches the table verbatim.
CORP_AFFIXES = ("주식회사", "(주)", "㈜", "유한회사", "(유)", "㈜")


def bare_name(name: str) -> str:
    """Strip 법인격 affixes and spaces so a filing's name matches CORPCODE.xml."""
    for affix in CORP_AFFIXES:
        name = name.replace(affix, "")
    return name.strip().replace(" ", "")


def resolve_corp(name: str) -> CorpRecord:
    """Find the one company matching a name, or refuse to guess.

    Args:
        name: company name (회사명) as it appears on a filing, with or
            without the 주식회사 prefix.
    Returns:
        The single matching CorpRecord.
    Raises:
        KeyError: no match — nothing to look up.
        ValueError: several matches. A wrong corp_code silently attaches another
            company's registration number, so this must not pick one.
    """
    target = bare_name(name)
    matches = [c for c in find_corp(target, exact=False) if bare_name(c.corp_name) == target]

    if not matches:
        raise KeyError(f"no DART company named {name!r}")
    if len(matches) > 1:
        found = ", ".join(f"{c.corp_code} {c.corp_name}" for c in matches)
        raise ValueError(f"{name!r} matches {len(matches)} companies: {found}")

    return matches[0]


def case_dir_for(corp_name: str) -> Path | None:
    """The case folder a company's filings belong in, or None when unrouted.

    The mapping is `corp_name` in each case folder's case_input.json, matched
    through `bare_name` so "주식회사 에이유씨" on a filing and "에이유씨" in
    CORPCODE.xml route to the same folder.

    Args:
        corp_name: company name (회사명), with or without legal-form (법인격)
            affixes.
    Returns:
        The single case folder claiming that company, or None when none does.
    Raises:
        ValueError: two folders claim the same company. Filing a download under
            the wrong applicant is the same class of error `resolve_corp`
            refuses to make, so this refuses to pick either.
    """
    # Deferred: `inventory` imports pdfplumber, and the DART client is the free,
    # document-parsing-free half of intake. Importing it shouldn't load that.
    from .inventory import RAW_DIR, case_corp_name

    target = bare_name(corp_name)
    matches = [
        case
        for case in sorted(RAW_DIR.glob("*"))
        if case.is_dir()
        and (name := case_corp_name(case)) is not None
        and bare_name(name) == target
    ]

    if not matches:
        return None
    if len(matches) > 1:
        found = ", ".join(case.name for case in matches)
        raise ValueError(f"{corp_name!r} is claimed by {len(matches)} case folders: {found}")

    return matches[0]


def hyphenate_brn(bizr_no: str) -> str:
    """Format a bare 사업자등록번호 as 3-2-5, the way the 사업자등록증 prints it."""
    digits = "".join(c for c in bizr_no if c.isdigit())
    if len(digits) != 10:
        raise ValueError(f"사업자등록번호 must be 10 digits, got {bizr_no!r}")

    return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"


def fetch_company(corp_code: str) -> CorpProfile:
    """Look up one company's profile (기업개황).

    This is where the business registration number (사업자등록번호), industry
    code (업종코드), and incorporation date (설립일) come from — none of which an
    audit report (감사보고서) prints, and the business registration certificate
    (사업자등록증) carries no industry code at all.

    Args:
        corp_code: the 8-digit DART code from `find_corp`.
    Returns:
        CorpProfile with DART's wire formats normalized to the repo's.
    """
    payload = _get_json("company.json", corp_code=corp_code)
    if payload.get("status") == NO_DATA:
        raise KeyError(f"no 기업개황 for corp_code {corp_code!r}")

    established = payload["est_dt"]
    return CorpProfile(
        corp_code=payload["corp_code"],
        corp_name=payload["corp_name"],
        # DART returns both bare: "8168100442" and "20160511". Every other place
        # these appear in the repo is hyphenated / ISO, so normalize on the way in.
        reg_number=hyphenate_brn(payload["bizr_no"]),
        industry_code=payload["induty_code"],
        established_date=f"{established[:4]}-{established[4:6]}-{established[6:]}",
        ceo=payload["ceo_nm"],
        address=payload["adres"],
    )


def list_filings(
    corp_code: str,
    bgn_de: str,
    end_de: str,
    pblntf_ty: str = "F",
) -> list[Filing]:
    """Search one company's disclosures.

    Args:
        corp_code: the 8-digit DART code from `find_corp`.
        bgn_de: search start, YYYYMMDD. The 3-month cap applies only when
            corp_code is omitted, so a multi-year range is fine here.
        end_de: search end, YYYYMMDD.
        pblntf_ty: disclosure type (공시유형), default F (외부감사관련) —
            where an audit report (감사보고서) lives.
    Returns:
        Matching filings, newest first. Empty when DART reports 013.
    """
    payload = _get_json(
        "list.json",
        corp_code=corp_code,
        bgn_de=bgn_de,
        end_de=end_de,
        pblntf_ty=pblntf_ty,
        page_count="100",
    )

    return [Filing.model_validate(row) for row in payload.get("list", [])]


def download_filing(rcept_no: str, dest_dir: Path) -> list[Path]:
    """Download one filing's original document files.

    DART serves the original as a ZIP of its own markup, which is not the PDF
    the web viewer offers — inspect what lands before feeding it to intake.

    Args:
        rcept_no: receipt number (접수번호) from `list_filings`.
        dest_dir: folder to extract into; created if missing.
    Returns:
        Paths of the extracted files.
    """
    raw = _get("document.xml", rcept_no=rcept_no)
    if raw[:2] != b"PK":
        raise RuntimeError(f"document.xml did not return a ZIP: {raw[:200]!r}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    archive = zipfile.ZipFile(io.BytesIO(raw))
    archive.extractall(dest_dir)

    return [dest_dir / name for name in archive.namelist()]


def filing_filename(filing: Filing) -> str:
    """A readable, unique filename for one filing's XML.

    `LineItem.source` carries whatever this returns, so it has to read like a
    document rather than like a receipt number — while still keeping the
    rcept_no, which is the only thing that traces a value back to DART.
    """
    # Keep it filesystem-safe: report names contain [] and () but also, on some
    # filings, a slash.
    report = filing.report_nm.replace("/", "-").strip()
    return f"[{filing.corp_name}]{report}_{filing.rcept_no}.xml"


def fetch_filing_xml(filing: Filing, dest_dir: Path) -> Path:
    """Download one filing as DART XML.

    The XML is what the OpenAPI actually serves, and it is richer than the PDF
    the web viewer offers: table structure, `<THEAD>` column headers, and unit
    attributes all survive here and are destroyed by the PDF rendering.

    Args:
        filing: the Filing record from `list_filings`.
        dest_dir: folder to write into; created if missing.
    Returns:
        Path to the written XML.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / filing_filename(filing)

    # These are immutable public documents and the endpoint is free, so an
    # existing file is always current. Skipping is politeness, not thrift.
    if path.exists():
        return path

    raw = _get("document.xml", rcept_no=filing.rcept_no)
    if raw[:2] != b"PK":
        raise RuntimeError(f"document.xml did not return a ZIP: {raw[:200]!r}")

    archive = zipfile.ZipFile(io.BytesIO(raw))
    members = archive.namelist()
    # An audit report (감사보고서) is one document. More than one member means
    # this is some other filing shape, and picking the first would quietly
    # extract the wrong thing.
    if len(members) != 1:
        raise RuntimeError(f"expected one document in {filing.rcept_no}, got {members}")

    path.write_bytes(archive.read(members[0]))
    return path


def fetch_filings(
    name: str,
    dest_dir: Path | None = None,
    count: int = 3,
    bgn_de: str = "20150101",
    end_de: str = "20301231",
    pblntf_ty: str = "F",
) -> list[Path]:
    """Download a company's most recent filings, newest first.

    This is the whole manual step, replaced: name in, documents on disk, ready
    for `walk_inventory` to classify.

    Args:
        name: company name (회사명) as it appears on a filing.
        dest_dir: case folder to download into. Defaults to the folder whose
            case_input.json claims this company, so a filing lands where
            `walk_inventory` will find it instead of in a side cache.
        count: how many filings to take, newest first. Consecutive audit
            reports (감사보고서) overlap by a fiscal year, so N filings give up
            to N+1 years.
        bgn_de: search start, YYYYMMDD.
        end_de: search end, YYYYMMDD.
        pblntf_ty: disclosure type (공시유형), default F (외부감사관련).
    Returns:
        Paths of the downloaded XML files.
    """
    corp = resolve_corp(name)

    # An unrouted company still gets its download — losing a fetched filing to a
    # missing config key would be worse than putting it somewhere neutral.
    if dest_dir is None:
        dest_dir = case_dir_for(name) or FILING_CACHE_DIR

    filings = list_filings(corp.corp_code, bgn_de, end_de, pblntf_ty)[:count]

    paths = []
    for index, filing in enumerate(filings):
        # DART is a public service on someone else's budget; don't hammer it.
        if index:
            time.sleep(REQUEST_DELAY)
        paths.append(fetch_filing_xml(filing, dest_dir))

    return paths


if __name__ == "__main__":
    # 에이유씨 is the multi-year case: six audit reports (감사보고서), FY2020 on.
    # 이앤케이 has only FY2025, so two fiscal years is its ceiling.
    for name in ("주식회사 에이유씨", "주식회사 이앤케이"):
        corp = resolve_corp(name)
        listed = "상장" if corp.is_listed else "비상장"
        print(f"\n{corp.corp_code} {corp.corp_name} ({listed})")

        case_dir = case_dir_for(name)
        route = case_dir.name if case_dir else f"unrouted -> {FILING_CACHE_DIR.name}/"
        print(f"  case folder {route}")

        profile = fetch_company(corp.corp_code)
        print(f"  사업자등록번호 {profile.reg_number}")
        print(f"  업종코드 {profile.industry_code}")
        print(f"  설립일 {profile.established_date}")

        for filing in list_filings(corp.corp_code, "20180101", "20261231"):
            print(f"  {filing.rcept_dt}  {filing.rcept_no}  {filing.report_nm}")
