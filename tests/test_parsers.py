from __future__ import annotations

import unittest

from huolala_power.parsers import parse_fixed_price, parse_total_distance


class ParserTests(unittest.TestCase):
    def test_parse_total_distance(self) -> None:
        self.assertEqual(parse_total_distance("总里程145公里"), 145)

    def test_parse_fixed_price(self) -> None:
        self.assertEqual(parse_fixed_price("运费一口价 1072.64元"), 1072.64)

    def test_does_not_parse_discount_total_as_fixed_price(self) -> None:
        self.assertIsNone(parse_fixed_price("总计 992.64元"))


if __name__ == "__main__":
    unittest.main()

