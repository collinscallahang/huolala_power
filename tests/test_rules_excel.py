from __future__ import annotations

import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

from huolala_power.excel_io import ADDRESS_ERROR_HEADER, ensure_address_error_column, identify_fields
from huolala_power.prototype_real_run import _check_address_consistency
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

    def test_adds_plain_error_column_only(self) -> None:
        rules = load_vehicle_rules(RULES)
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["供应商名称", "发货地址", "距离", "到货地址", "厢式货车&飞翼车 9.6"])
        sheet.cell(row=1, column=3).fill = PatternFill(fill_type="solid", fgColor="FFF2CC")

        field_map = identify_fields(sheet, rules)
        address_error_col = ensure_address_error_column(sheet, field_map)

        self.assertNotIn("地址不一致汇总", workbook.sheetnames)
        error_header = sheet.cell(row=field_map.header_row, column=address_error_col)
        self.assertEqual(error_header.value, ADDRESS_ERROR_HEADER)
        self.assertIsNone(error_header.fill.fill_type)

    def test_high_similarity_address_keeps_error_analysis_empty(self) -> None:
        message = _check_address_consistency(
            "上海市闵行区测试路1号",
            "上海市闵行区测试路2号",
            "上海市闵行区测试路1号",
            "上海市闵行区测试路2号",
        )

        self.assertEqual(message, "")

    def test_low_similarity_address_writes_error_analysis(self) -> None:
        message = _check_address_consistency(
            "上海市闵行区测试路1号",
            "上海市闵行区测试路2号",
            "北京市朝阳区建国路99号",
            "上海市闵行区测试路2号",
        )

        self.assertIn("发货地址相似度", message)
        self.assertIn("需人工核对", message)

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
