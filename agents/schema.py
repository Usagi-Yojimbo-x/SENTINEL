"""Pydantic models the extraction agents fill from applicant documents."""

from typing import Literal
from pydantic import BaseModel


class EntityInfo(BaseModel):
    corp_name: str
    established_date: str
    ceo: str
    address: str
    phone: str


class Header(BaseModel):
    doc_type: str
    is_amendment: bool
    filing_date: str
    original_filing_date: str | None
    amendment_reason: str | None


class BizReg(BaseModel):
    brn: str | None  # 등록번호
    tax_type: Literal["individual", "corporation"] | None  # 과세유형
    company_name: str | None  # 상호
    representative: str | None  # 성명
    business_start_date: str | None  # 개업연월일
    address: str | None  # 사업장 소재지
    business_type: list[str] | None  # 업태
    business_item: list[str] | None  # 종목


class LineItem(BaseModel):
    value: int
    unit: str
    source: str  # document the value was read from
    page: str
    fy: int | None


class BalanceSheet(BaseModel):
    total_assets: LineItem | None  # 자산총계
    current_assets: LineItem | None  # 유동자산
    noncurrent_assets: LineItem | None  # 비유동자산
    total_liabilities: LineItem | None  # 부채총계
    current_liabilities: LineItem | None  # 유동부채
    noncurrent_liabilities: LineItem | None  # 비유동부채
    total_equity: LineItem | None  # 자본총계
    cash: LineItem | None  # 현금및현금성자산
    trade_receivables: LineItem | None  # 매출채권
    inventory: LineItem | None  # 재고자산
    short_term_borrowings: LineItem | None  # 단기차입금
    trade_payables: LineItem | None


class Extracted(BaseModel):
    header: Header
    entity_info: EntityInfo
    balance_sheet: BalanceSheet
