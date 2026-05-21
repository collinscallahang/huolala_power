from __future__ import annotations

import unittest
from pathlib import Path

from openpyxl import load_workbook

from huolala_power.excel_io import identify_fields
from huolala_power.rules import load_vehicle_rules, match_vehicle_rule


ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "config" / "vehicle_rules.csv"
SAMPLE_DIR = Path(r"D:\codex\auto_input2.0\input")


class RulesAndExcelTests(unittest.TestCase):
    def test_load_rules_and_match_96(self) -> None:
        rules = load_vehicle_rules(RULES)
        self.assertGreaterEqual(len(rules), 8)

        rule = match_vehicle_rule("厢式货车&飞翼车 9.6", rules)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.web_length, "9米6")
        self.assertEqual(rule.web_requirements, ("厢式货车", "飞翼车"))

    def test_unmatched_vehicle_header_is_ignored(self) -> None:
        rules = load_vehicle_rules(RULES)
        self.assertIsNone(match_vehicle_rule("完全未知车型 99.9", rules))

    def test_identify_fields_on_f4_sample(self) -> None:
        self._assert_sample("样本 - F4.xlsx", 37)

    def test_identify_fields_on_f3_sample(self) -> None:
        self._assert_sample("样本 - F3.xlsx", 61)

    def _assert_sample(self, filename: str, expected_rows: int) -> None:
        path = SAMPLE_DIR / filename
        if not path.exists():
            self.skipTest(f"sample workbook not found: {path}")

        rules = load_vehicle_rules(RULES)
        workbook = load_workbook(path)
        sheet = workbook.active
        field_map = identify_fields(sheet, rules)

        self.assertEqual(sheet.max_row, expected_rows)
        self.assertEqual(field_map.header_row, 2)
        self.assertEqual(field_map.supplier_col, 2)
        self.assertEqual(field_map.from_address_col, 3)
        self.assertEqual(field_map.distance_col, 4)
        self.assertEqual(field_map.to_address_col, 8)
        self.assertEqual([vehicle.rule.web_length for vehicle in field_map.vehicle_columns[:3]], ["9米6", "13米", "17米5"])
        self.assertEqual([vehicle.column_letter for vehicle in field_map.vehicle_columns[:3]], ["E", "F", "G"])


if __name__ == "__main__":
    unittest.main()

