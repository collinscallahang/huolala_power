from __future__ import annotations

import unittest

from huolala_power.address_match import address_similarity, choose_best_address
from huolala_power.text_utils import extract_city


class AddressMatchTests(unittest.TestCase):
    def test_high_similarity_address_auto_selects(self) -> None:
        original = "安徽省合肥市肥西县蓬莱路2869号"
        candidates = ["安徽省合肥市肥西县蓬莱路2869号", "安徽省合肥市蜀山区通辽路220米"]

        selection = choose_best_address(original, candidates)

        self.assertEqual(selection.severity, "ok")
        self.assertIsNotNone(selection.selected)
        self.assertGreaterEqual(selection.selected.score, 0.8)

    def test_missing_house_number_blocks_auto_select(self) -> None:
        score = address_similarity("安徽省合肥市肥西县蓬莱路2869号", "安徽省合肥市肥西县蓬莱路")

        self.assertLess(score.score, 0.8)
        self.assertFalse(score.auto_select_allowed)

    def test_low_similarity_is_severe(self) -> None:
        selection = choose_best_address("安徽省合肥市肥西县蓬莱路2869号", ["北京市朝阳区建国路1号"])

        self.assertEqual(selection.severity, "severe")
        self.assertIsNone(selection.selected)

    def test_reordered_company_and_address_scores_high(self) -> None:
        original = "安徽省滁州市南谯区全椒路155号(滁州光启汽车零部件有限公司)"
        candidate = "滁州光启汽车零部件有限公司 安徽省滁州市南谯区全椒路155号"

        score = address_similarity(original, candidate)

        self.assertGreaterEqual(score.score, 0.8)
        self.assertTrue(score.auto_select_allowed)

    def test_extract_city(self) -> None:
        self.assertEqual(extract_city("安徽省合肥市肥西县蓬莱路2869号"), "合肥市")


if __name__ == "__main__":
    unittest.main()
