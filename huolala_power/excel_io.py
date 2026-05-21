from __future__ import annotations

from copy import copy
from datetime import datetime
from pathlib import Path
from typing import Iterable

from openpyxl import load_workbook
from openpyxl.cell import Cell
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .models import FieldMap, VehicleColumn
from .rules import match_vehicle_rule
from .text_utils import display_text, normalize_text


REQUIRED_FIELDS = {
    "供应商名称": "supplier_col",
    "发货地址": "from_address_col",
    "到货地址": "to_address_col",
    "距离": "distance_col",
}

ADDRESS_ERROR_HEADER = "地址错误分析"
ADDRESS_SUMMARY_SHEET = "地址不一致汇总"
YELLOW_FILL = PatternFill(fill_type="solid", fgColor="FFF2CC")
RED_FILL = PatternFill(fill_type="solid", fgColor="F4CCCC")


def timestamped_output_path(excel_path: str | Path) -> Path:
    source = Path(excel_path)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return source.with_name(f"{source.stem}_货拉拉报价结果_{stamp}{source.suffix}")


def _cell_text(cell: Cell) -> str:
    return display_text(cell.value)


def _find_header_row(sheet: Worksheet, scan_rows: int = 20) -> tuple[int, dict[str, int]]:
    best_row = 1
    best_matches: dict[str, int] = {}

    for row in range(1, min(sheet.max_row, scan_rows) + 1):
        matches: dict[str, int] = {}
        for col in range(1, sheet.max_column + 1):
            text = normalize_text(sheet.cell(row=row, column=col).value)
            for header in REQUIRED_FIELDS:
                if normalize_text(header) == text or normalize_text(header) in text:
                    matches[REQUIRED_FIELDS[header]] = col
        if len(matches) > len(best_matches):
            best_row = row
            best_matches = matches
        if len(best_matches) == len(REQUIRED_FIELDS):
            break

    missing = [name for name, attr in REQUIRED_FIELDS.items() if attr not in best_matches]
    if missing:
        raise ValueError(f"未识别到必需字段: {', '.join(missing)}")
    return best_row, best_matches


def _combined_header(sheet: Worksheet, header_row: int, col: int) -> str:
    parts: list[str] = []
    for row in range(max(1, header_row - 2), header_row + 1):
        value = _cell_text(sheet.cell(row=row, column=col))
        if not value:
            continue
        if normalize_text(value) in {normalize_text(item) for item in REQUIRED_FIELDS}:
            continue
        if value not in parts:
            parts.append(value)
    return " ".join(parts).strip()


def _copy_header_style(source: Cell, target: Cell) -> None:
    if source.has_style:
        target.font = copy(source.font)
        target.fill = copy(source.fill)
        target.border = copy(source.border)
        target.alignment = copy(source.alignment)
        target.number_format = source.number_format
        target.protection = copy(source.protection)


def identify_fields(sheet: Worksheet, rules) -> FieldMap:
    header_row, matches = _find_header_row(sheet)
    vehicle_columns: list[VehicleColumn] = []
    required_cols = set(matches.values())

    address_error_col: int | None = None
    for col in range(1, sheet.max_column + 1):
        text = _cell_text(sheet.cell(row=header_row, column=col))
        if normalize_text(text) == normalize_text(ADDRESS_ERROR_HEADER):
            address_error_col = col

    for col in range(1, sheet.max_column + 1):
        if col in required_cols:
            continue
        header = _combined_header(sheet, header_row, col)
        if not header:
            continue
        rule = match_vehicle_rule(header, rules)
        if rule:
            vehicle_columns.append(
                VehicleColumn(
                    column_index=col,
                    column_letter=get_column_letter(col),
                    header=header,
                    rule=rule,
                )
            )

    return FieldMap(
        sheet_name=sheet.title,
        header_row=header_row,
        data_start_row=header_row + 1,
        supplier_col=matches["supplier_col"],
        from_address_col=matches["from_address_col"],
        to_address_col=matches["to_address_col"],
        distance_col=matches["distance_col"],
        address_error_col=address_error_col,
        vehicle_columns=tuple(vehicle_columns),
    )


def ensure_address_error_column(sheet: Worksheet, field_map: FieldMap) -> int:
    if field_map.address_error_col:
        return field_map.address_error_col
    col = sheet.max_column + 1
    header_cell = sheet.cell(row=field_map.header_row, column=col, value=ADDRESS_ERROR_HEADER)
    source_cell = sheet.cell(row=field_map.header_row, column=field_map.distance_col)
    _copy_header_style(source_cell, header_cell)
    return col


def prepare_output_workbook(excel_path: str | Path, sheet_name: str | None, rules):
    workbook = load_workbook(excel_path)
    sheet = workbook[sheet_name] if sheet_name else workbook.active
    field_map = identify_fields(sheet, rules)
    address_col = ensure_address_error_column(sheet, field_map)
    field_map = FieldMap(
        sheet_name=field_map.sheet_name,
        header_row=field_map.header_row,
        data_start_row=field_map.data_start_row,
        supplier_col=field_map.supplier_col,
        from_address_col=field_map.from_address_col,
        to_address_col=field_map.to_address_col,
        distance_col=field_map.distance_col,
        address_error_col=address_col,
        vehicle_columns=field_map.vehicle_columns,
    )
    ensure_address_summary_sheet(workbook)
    return workbook, sheet, field_map


def ensure_address_summary_sheet(workbook):
    if ADDRESS_SUMMARY_SHEET in workbook.sheetnames:
        del workbook[ADDRESS_SUMMARY_SHEET]
    sheet = workbook.create_sheet(ADDRESS_SUMMARY_SHEET)
    sheet.append(
        [
            "Excel行号",
            "供应商名称",
            "Excel发货地址",
            "网页发货地址",
            "发货地址相似度",
            "Excel到货地址",
            "网页到货地址",
            "到货地址相似度",
            "处理结果",
            "人工复核建议",
        ]
    )
    return sheet


def append_address_mismatch(
    workbook,
    row_number: int,
    supplier: str,
    excel_from: str,
    web_from: str,
    from_score: float,
    excel_to: str,
    web_to: str,
    to_score: float,
    result: str,
    advice: str,
) -> None:
    sheet = workbook[ADDRESS_SUMMARY_SHEET]
    sheet.append(
        [
            row_number,
            supplier,
            excel_from,
            web_from,
            from_score,
            excel_to,
            web_to,
            to_score,
            result,
            advice,
        ]
    )


def mark_row(sheet: Worksheet, row_number: int, field_map: FieldMap, fill: PatternFill) -> None:
    last_col = max(sheet.max_column, field_map.address_error_col or sheet.max_column)
    for col in range(1, last_col + 1):
        sheet.cell(row=row_number, column=col).fill = copy(fill)


def row_values(sheet: Worksheet, row_number: int, field_map: FieldMap) -> dict[str, str]:
    return {
        "supplier": _cell_text(sheet.cell(row=row_number, column=field_map.supplier_col)),
        "from_address": _cell_text(sheet.cell(row=row_number, column=field_map.from_address_col)),
        "to_address": _cell_text(sheet.cell(row=row_number, column=field_map.to_address_col)),
    }


def should_process_cell(value: object, strategy: str) -> bool:
    if strategy == "all":
        return True
    text = display_text(value)
    if strategy == "failed":
        return "失败" in text or "错误" in text
    return text == ""


def iter_target_rows(start_row: int, rows: int, max_row: int) -> Iterable[int]:
    end_row = min(max_row, start_row + rows - 1)
    return range(start_row, end_row + 1)

