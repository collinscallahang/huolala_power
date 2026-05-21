from __future__ import annotations

import re
import unicodedata
from collections import Counter


_SPACE_RE = re.compile(r"\s+")
_HOUSE_NO_RE = re.compile(
    r"(\d+(?:-\d+)?\s*(?:号|弄|栋|幢|座|单元|室|楼|层|组|号楼|路|街|巷))",
    re.IGNORECASE,
)
_PAREN_RE = re.compile(r"[\(（]([^()（）]{3,80})[\)）]")
_ORG_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9·（）()]{2,40}(?:有限公司|公司|工厂|园区|学校|学院|停车场|管委会))")
_ROAD_RE = re.compile(r"([\u4e00-\u9fff]{1,12}(?:路|街|大道|巷|镇|区|县)\d*(?:号)?)")
_CITY_AFTER_PROVINCE_RE = re.compile(r"(?:省|自治区|特别行政区)([\u4e00-\u9fff]{2,12}市)")
_CITY_RE = re.compile(r"([\u4e00-\u9fff]{2,12}市)")


def normalize_text(value: object) -> str:
    text = "" if value is None else str(value)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("，", ",").replace("；", ";").replace("＆", "&")
    text = _SPACE_RE.sub("", text)
    return text.strip().lower()


def display_text(value: object) -> str:
    text = "" if value is None else str(value)
    return unicodedata.normalize("NFKC", text).strip()


def extract_house_tokens(address: str) -> set[str]:
    normalized = normalize_text(address)
    return {m.group(1).replace(" ", "") for m in _HOUSE_NO_RE.finditer(normalized)}


def extract_key_phrases(address: str) -> set[str]:
    text = normalize_text(address)
    phrases = set(extract_house_tokens(text))
    for regex in (_PAREN_RE, _ORG_RE, _ROAD_RE):
        for match in regex.finditer(text):
            phrase = normalize_text(match.group(1))
            if len(phrase) >= 3:
                phrases.add(phrase)
    return phrases


def extract_city(address: str) -> str:
    text = normalize_text(address)
    match = _CITY_AFTER_PROVINCE_RE.search(text)
    if match:
        return match.group(1)
    match = _CITY_RE.search(text)
    return match.group(1) if match else ""


def levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a

    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            insert = current[j - 1] + 1
            delete = previous[j] + 1
            replace = previous[j - 1] + (ca != cb)
            current.append(min(insert, delete, replace))
        previous = current
    return previous[-1]


def levenshtein_similarity(a: str, b: str) -> float:
    left = normalize_text(a)
    right = normalize_text(b)
    longest = max(len(left), len(right))
    if longest == 0:
        return 1.0
    return max(0.0, 1.0 - levenshtein_distance(left, right) / longest)


def char_ngrams(text: str, n: int = 2) -> Counter[str]:
    normalized = normalize_text(text)
    if not normalized:
        return Counter()
    if len(normalized) <= n:
        return Counter([normalized])
    return Counter(normalized[i : i + n] for i in range(len(normalized) - n + 1))


def cosine_similarity(a: str, b: str, n: int = 2) -> float:
    left = char_ngrams(a, n)
    right = char_ngrams(b, n)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0

    dot = sum(count * right.get(token, 0) for token, count in left.items())
    left_norm = sum(count * count for count in left.values()) ** 0.5
    right_norm = sum(count * count for count in right.values()) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)
