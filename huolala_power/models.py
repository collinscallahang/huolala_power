from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class VehicleRule:
    name: str
    excel_keywords: tuple[str, ...]
    web_length: str
    web_requirements: tuple[str, ...]
    enabled: bool = True


@dataclass(frozen=True)
class VehicleColumn:
    column_index: int
    column_letter: str
    header: str
    rule: VehicleRule


@dataclass(frozen=True)
class FieldMap:
    sheet_name: str
    header_row: int
    data_start_row: int
    supplier_col: int
    from_address_col: int
    to_address_col: int
    distance_col: int
    address_error_col: int | None
    vehicle_columns: tuple[VehicleColumn, ...]


@dataclass(frozen=True)
class AddressScore:
    candidate: str
    score: float
    reason: str = ""
    auto_select_allowed: bool = True


@dataclass(frozen=True)
class AddressSelection:
    original: str
    candidates: tuple[AddressScore, ...]
    selected: AddressScore | None
    severity: str
    reason: str


@dataclass
class QuoteAttempt:
    row_number: int
    supplier: str
    vehicle_header: str
    web_length: str
    web_requirements: tuple[str, ...]
    distance: float | None = None
    price: float | None = None
    success: bool = False
    warning: str = ""
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunArtifacts:
    output_excel: Path
    text_log: Path
    jsonl_log: Path

