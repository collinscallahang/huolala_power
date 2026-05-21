from __future__ import annotations

import csv
from pathlib import Path

from .models import VehicleRule
from .text_utils import normalize_text


TRUE_VALUES = {"1", "true", "yes", "y", "是", "启用", "enabled"}


def _split_semicolon(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    normalized = value.replace("；", ";")
    return tuple(item.strip() for item in normalized.split(";") if item.strip())


def _enabled(value: str | None) -> bool:
    if value is None or value == "":
        return True
    return normalize_text(value) in TRUE_VALUES


def load_vehicle_rules(path: str | Path) -> tuple[VehicleRule, ...]:
    rules_path = Path(path)
    with rules_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rules: list[VehicleRule] = []
        for index, row in enumerate(reader, start=2):
            name = (row.get("规则名称") or row.get("name") or f"规则{index}").strip()
            keywords = _split_semicolon(row.get("Excel表头关键词") or row.get("excel_headers"))
            web_length = (row.get("网页车长") or row.get("car_length") or "").strip()
            requirements = _split_semicolon(row.get("网页车型要求") or row.get("vehicle_requirements"))
            enabled = _enabled(row.get("启用") or row.get("enabled"))
            if not keywords or not web_length:
                continue
            rules.append(
                VehicleRule(
                    name=name,
                    excel_keywords=keywords,
                    web_length=web_length,
                    web_requirements=requirements,
                    enabled=enabled,
                )
            )
    return tuple(rules)


def match_vehicle_rule(header: str, rules: tuple[VehicleRule, ...]) -> VehicleRule | None:
    normalized_header = normalize_text(header)
    for rule in rules:
        if not rule.enabled:
            continue
        for keyword in rule.excel_keywords:
            if normalize_text(keyword) in normalized_header:
                return rule
    return None

