from __future__ import annotations

import re


_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")


def parse_total_distance(text: object) -> float | None:
    value = "" if text is None else str(text)
    match = _NUMBER_RE.search(value.replace(",", ""))
    return float(match.group(1)) if match else None


def parse_fixed_price(text: object) -> float | None:
    value = "" if text is None else str(text)
    if "运费一口价" not in value:
        return None
    tail = value.split("运费一口价", 1)[1]
    match = _NUMBER_RE.search(tail.replace(",", ""))
    return float(match.group(1)) if match else None

