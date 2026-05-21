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
        self.assertIsNotNone(selection.selected)
        self.assertEqual(selection.selected.candidate, "北京市朝阳区建国路1号")

    def test_reordered_company_and_address_scores_high(self) -> None:
        original = "安徽省滁州市南谯区全椒路155号(滁州光启汽车零部件有限公司)"
        candidate = "滁州光启汽车零部件有限公司 安徽省滁州市南谯区全椒路155号"

        score = address_similarity(original, candidate)

        self.assertGreaterEqual(score.score, 0.8)
        self.assertTrue(score.auto_select_allowed)

    def test_same_house_number_wrong_road_blocks_auto_select(self) -> None:
        score = address_similarity(
            "安徽江淮松芝空调有限公司(紫石路),安徽省合肥市肥西县蓬莱路2869号",
            "安徽江淮松芝空调有限公司(紫石路店) 安徽省合肥市肥西县紫石路2869号",
        )

        self.assertLess(score.score, 0.8)
        self.assertFalse(score.auto_select_allowed)

    def test_auxiliary_address_is_penalized_when_not_requested(self) -> None:
        original = "安徽江淮松芝空调有限公司(紫石路),安徽省合肥市肥西县蓬莱路2869号"
        main = "安徽江淮松芝空调有限公司 安徽省合肥市肥西县蓬莱路2869号"
        parking = "安徽江淮松芝空调有限公司(紫石路店)-停车场 安徽省合肥市肥西县蓬莱路2869号安徽江淮松芝空调有限公司"

        main_score = address_similarity(original, main)
        parking_score = address_similarity(original, parking)

        self.assertGreater(main_score.score, parking_score.score)
        self.assertIn("附属点", parking_score.reason)

    def test_close_auxiliary_candidates_still_select_best_candidate(self) -> None:
        original = "安徽江淮松芝空调有限公司(紫石路),安徽省合肥市肥西县蓬莱路2869号"
        candidates = [
            "安徽江淮松芝空调有限公司(紫石路店)-停车场 安徽省合肥市肥西县蓬莱路2869号安徽江淮松芝空调有限公司",
            "安徽江淮松芝空调有限公司(紫石路店)停车场-出入口 安徽省合肥市肥西县蓬莱路2869号",
        ]

        selection = choose_best_address(original, candidates)

        self.assertEqual(selection.severity, "suspect")
        self.assertIsNotNone(selection.selected)
        self.assertIn(selection.selected.candidate, candidates)

    def test_company_match_beats_same_road_house_other_company(self) -> None:
        original = "安徽省滁州市南谯区全椒路155号(滁州光启汽车零部件有限公司)"
        candidates = [
            "国家级滁州经济技术开发区管委会 安徽省滁州市南谯区全椒路155号",
            "滁州光启汽车零部件有限公司 安徽省滁州市南谯区全椒路155号",
            "安徽瀛顶商务发展有限公司 安徽省滁州市南谯区全椒路155号",
        ]

        selection = choose_best_address(original, candidates)

        self.assertEqual(selection.severity, "ok")
        self.assertIsNotNone(selection.selected)
        self.assertEqual(selection.selected.candidate, candidates[1])
        self.assertGreater(selection.selected.score, selection.candidates[1].score)

    def test_road_house_match_ignores_preceding_context(self) -> None:
        score = address_similarity(
            "安徽省合肥市包河区包河工业区管委会上海路9号",
            "安徽省合肥市包河区包河工业区上海路9号",
        )

        self.assertGreaterEqual(score.score, 0.8)
        self.assertTrue(score.auto_select_allowed)

    def test_parenthetical_company_mismatch_blocks_auto_select(self) -> None:
        score = address_similarity(
            "安徽省滁州市南谯区全椒路168号(滁州光启汽车零部件有限公司)",
            "安徽省滁州市南谯区全椒路168号传林汽车服务中心",
        )

        self.assertFalse(score.auto_select_allowed)
        self.assertIn("括号内公司名", score.reason)

    def test_supplier_hint_breaks_same_address_tie(self) -> None:
        candidates = [
            "苏州云燕和精密金属材料有限公司 江苏省苏州市昆山市玉山镇晨丰路238号8厂房",
            "麦格纳高新区分公司 江苏省苏州市昆山市玉山镇晨丰路238号美国工业园19栋",
            "美国工业村 江苏省苏州市昆山市玉山镇高新区晨丰路238号",
        ]

        selection = choose_best_address(
            "江苏省苏州市昆山市玉山镇晨丰路238号",
            candidates,
            hint="麦格纳汽车闭锁系统集成(昆山)有限公司",
        )

        self.assertEqual(selection.severity, "ok")
        self.assertIsNotNone(selection.selected)
        self.assertEqual(selection.selected.candidate, candidates[1])

    def test_equivalent_top_candidates_can_auto_select(self) -> None:
        candidates = [
            "江苏省镇江市丹阳市江苏海德莱特车业科技有限公司1号厂房 江苏省镇江市丹阳市江苏海德莱特车业科技有限公司1号厂房",
            "江苏海德莱特车业科技有限公司1号厂房 江苏省镇江市丹阳市江苏海德莱特车业科技有限公司1号厂房",
            "江苏海德莱特车业科技有限公司1号厂房(南门) 江苏省镇江市丹阳市江苏海德莱特车业科技有限公司1号厂房",
        ]

        selection = choose_best_address(
            "江苏海德莱特车业科技有限公司1号厂房,江苏省镇江市丹阳市",
            candidates,
            hint="江苏海德莱特智能科技股份有限公司",
        )

        self.assertEqual(selection.severity, "ok")
        self.assertIsNotNone(selection.selected)
        self.assertIn(selection.selected.candidate, candidates[:2])

    def test_extract_city(self) -> None:
        self.assertEqual(extract_city("安徽省合肥市肥西县蓬莱路2869号"), "合肥市")


if __name__ == "__main__":
    unittest.main()
