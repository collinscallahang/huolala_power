from __future__ import annotations

import re

from .models import AddressScore, AddressSelection
from .text_utils import cosine_similarity, extract_house_tokens, extract_key_phrases, levenshtein_similarity, normalize_text


_AUXILIARY_TERMS = (
    "停车场",
    "出入口",
    "东门",
    "西门",
    "南门",
    "北门",
    "东北门",
    "西北门",
    "东南门",
    "西南门",
    "正门",
    "侧门",
    "后门",
    "门岗",
    "门口",
    "一门",
    "1门",
    "东1门",
    "西1门",
    "南1门",
    "北1门",
    "快递柜",
    "充电站",
    "门卫室",
    "附近",
    "旁",
)
_ROAD_HOUSE_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9·]{1,24}(?:大道|路|街|巷))(\d+(?:-\d+)?号)")
_ORG_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9·（）()]{2,40}(?:有限公司|公司|工厂|分厂|园区|学校|学院|停车场|管委会))")
_PAREN_RE = re.compile(r"[\(（]([^()（）]{2,80})[\)）]")


def _road_house_variants(road_part: str, house_part: str) -> tuple[str, ...]:
    marker = next((item for item in ("大道", "路", "街", "巷") if road_part.endswith(item)), "")
    if not marker:
        return (road_part + house_part,)
    stem = road_part[: -len(marker)]
    variants = {road_part + house_part}
    for width in range(2, min(8, len(stem)) + 1):
        variants.add(stem[-width:] + marker + house_part)
    return tuple(sorted(variants, key=len))


def _extract_road_house_token_groups(address: str) -> tuple[tuple[str, ...], ...]:
    text = normalize_text(address)
    return tuple(_road_house_variants(match.group(1), match.group(2)) for match in _ROAD_HOUSE_RE.finditer(text))


def _extract_road_house_tokens(address: str) -> set[str]:
    return {token for group in _extract_road_house_token_groups(address) for token in group}


def _extract_org_tokens(address: str) -> set[str]:
    text = normalize_text(address)
    tokens = {normalize_text(match.group(1)) for match in _ORG_RE.finditer(text)}
    for match in _PAREN_RE.finditer(text):
        content = normalize_text(match.group(1))
        for org_match in _ORG_RE.finditer(content):
            tokens.add(normalize_text(org_match.group(1)))
    return tokens


def _extract_parenthetical_org_tokens(address: str) -> set[str]:
    text = normalize_text(address)
    tokens = set()
    for match in _PAREN_RE.finditer(text):
        content = normalize_text(match.group(1))
        for org_match in _ORG_RE.finditer(content):
            tokens.add(normalize_text(org_match.group(1)))
    return tokens


def _org_token_matches(original_token: str, candidate_text: str) -> bool:
    if original_token in candidate_text:
        return True
    for candidate_token in _extract_org_tokens(candidate_text):
        if candidate_token in original_token or original_token in candidate_token:
            return True
    return False


def _unrequested_auxiliary_terms(original: str, candidate: str) -> list[str]:
    original_text = normalize_text(original)
    candidate_text = normalize_text(candidate)
    return [term for term in _AUXILIARY_TERMS if term in candidate_text and term not in original_text]


def _append_reason(reason: str, extra: str) -> str:
    return f"{reason}；{extra}" if reason else extra


def _candidate_name_part(candidate: str) -> str:
    text = str(candidate or "").strip()
    parts = re.split(r"\s+(?=[\u4e00-\u9fff]{2,}(?:省|市|区|县))", text, maxsplit=1)
    if len(parts) > 1 and parts[0].strip():
        return parts[0].strip()
    match = re.search(r"[\u4e00-\u9fff]{2,}(?:省|市|区|县)", text)
    if match and match.start() > 0:
        return text[: match.start()].strip()
    return text


_GENERIC_NAME_TERMS = (
    "有限责任公司",
    "股份有限公司",
    "有限公司",
    "分公司",
    "高新区",
    "公司",
    "股份",
    "集团",
    "管理",
    "智能",
    "科技",
    "汽车",
    "闭锁",
    "系统",
    "集成",
    "电子",
    "电器",
    "零部件",
    "部件",
    "机电",
    "工业",
)


def _meaningful_name(value: str) -> str:
    text = normalize_text(_candidate_name_part(value))
    text = re.sub(r"\([^)]*\)", "", text)
    for term in _GENERIC_NAME_TERMS:
        text = text.replace(term, "")
    return text


def _longest_common_substring_length(left: str, right: str) -> int:
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    best = 0
    for left_char in left:
        current = [0]
        for index, right_char in enumerate(right, start=1):
            value = previous[index - 1] + 1 if left_char == right_char else 0
            current.append(value)
            best = max(best, value)
        previous = current
    return best


def _hint_score(hint: str, candidate: str) -> float:
    hint_normalized = normalize_text(hint)
    if not hint_normalized:
        return 0.0
    hint_name = _meaningful_name(hint)
    candidate_name = _meaningful_name(candidate)
    common = _longest_common_substring_length(hint_name, candidate_name)
    brand_score = 0.0 if common < 3 else min(1.0, common / max(3, min(8, len(hint_name))))
    return max(brand_score, 0.1 * cosine_similarity(hint_normalized, candidate, n=2))


def _candidates_are_equivalent(left: str, right: str) -> bool:
    return address_similarity(left, right).score >= 0.9


def address_similarity(original: str, candidate: str) -> AddressScore:
    original_tokens = extract_house_tokens(original)
    original_road_house_groups = _extract_road_house_token_groups(original)
    original_org_tokens = _extract_org_tokens(original)
    original_parenthetical_org_tokens = _extract_parenthetical_org_tokens(original)
    candidate_org_tokens = _extract_org_tokens(candidate)
    candidate_normalized = normalize_text(candidate)
    missing_tokens = [token for token in original_tokens if token not in candidate_normalized]
    missing_road_house_tokens = [
        group[0] for group in original_road_house_groups if not any(token in candidate_normalized for token in group)
    ]
    matched_org_tokens = [token for token in original_org_tokens if _org_token_matches(token, candidate_normalized)]
    missing_parenthetical_org_tokens = [
        token for token in original_parenthetical_org_tokens if not _org_token_matches(token, candidate_normalized)
    ]
    auxiliary_terms = _unrequested_auxiliary_terms(original, candidate)

    edit_score = levenshtein_similarity(original, candidate)
    gram_score = cosine_similarity(original, candidate, n=2)
    score = 0.58 * edit_score + 0.42 * gram_score
    allowed = True
    reason = ""

    if missing_tokens:
        score = min(score, 0.79)
        allowed = False
        reason = "原地址含门牌号/楼号等关键数字信息，推荐地址缺失"
    elif missing_road_house_tokens:
        score = min(score, 0.78)
        allowed = False
        reason = "原地址含道路门牌组合，推荐地址道路或门牌不一致"
    else:
        original_phrases = extract_key_phrases(original)
        candidate_normalized = normalize_text(candidate)
        if original_phrases:
            matched = [phrase for phrase in original_phrases if phrase in candidate_normalized]
            key_score = len(matched) / len(original_phrases)
            if key_score >= 0.5:
                score = max(score, 0.55 + 0.36 * key_score)
            if key_score >= 0.75 and original_tokens:
                score = max(score, 0.86)
        if original_road_house_groups:
            score = max(score, min(0.9, 0.84 + 0.06 * edit_score))
        if original_org_tokens:
            if matched_org_tokens:
                score = max(score, 0.92)
            elif candidate_org_tokens:
                score = min(score, 0.82)
                reason = _append_reason(reason, "推荐地址包含不匹配公司名")
            else:
                score = min(score, 0.84)
        if missing_parenthetical_org_tokens:
            allowed = False
            reason = _append_reason(reason, "推荐地址缺失括号内公司名: " + "、".join(missing_parenthetical_org_tokens))

    if auxiliary_terms:
        penalty = min(0.18, 0.08 * len(auxiliary_terms))
        score -= penalty
        allowed = False
        reason = _append_reason(reason, "推荐地址包含原地址未说明的附属点: " + "、".join(auxiliary_terms))

    return AddressScore(
        candidate=candidate,
        score=round(max(0.0, min(1.0, score)), 4),
        reason=reason,
        auto_select_allowed=allowed,
    )


def choose_best_address(
    original: str,
    candidates: list[str] | tuple[str, ...],
    *,
    hint: str = "",
) -> AddressSelection:
    raw_scores = tuple(address_similarity(original, candidate) for candidate in candidates if candidate.strip())
    hint_scores = {item.candidate: _hint_score(hint, item.candidate) for item in raw_scores}
    scores = tuple(
        sorted(
            raw_scores,
            key=lambda item: (
                item.score,
                hint_scores[item.candidate],
                not _unrequested_auxiliary_terms(original, item.candidate),
            ),
            reverse=True,
        )
    )
    if not scores:
        return AddressSelection(
            original=original,
            candidates=(),
            selected=None,
            severity="failed",
            reason="地址没有推荐结果",
        )

    best = scores[0]

    if best.score < 0.5:
        severity = "severe"
        selected = best
        reason = "推荐地址最高相似度低于 0.5，已按最高相似度选择候选地址"
    elif best.score < 0.8:
        severity = "suspect"
        selected = best
        reason = "推荐地址最高相似度低于 0.8，已按最高相似度选择候选地址"
    elif not best.auto_select_allowed:
        severity = "suspect"
        selected = best
        reason = (best.reason or "推荐地址缺失关键地址信息") + "，已按最高相似度选择候选地址"
    elif len(scores) > 1 and scores[1].score >= 0.8 and scores[1].auto_select_allowed and best.score - scores[1].score < 0.03:
        second = scores[1]
        best_hint = hint_scores[best.candidate]
        second_hint = hint_scores[second.candidate]
        hint_resolves_tie = bool(hint) and best_hint >= 0.12 and best_hint - second_hint >= 0.03
        equivalent_candidates = _candidates_are_equivalent(best.candidate, second.candidate)
        if hint_resolves_tie or equivalent_candidates:
            severity = "ok"
            selected = best
            reason = "自动选择最高相似度推荐地址"
        else:
            severity = "suspect"
            selected = best
            reason = f"前两名推荐地址相似度过近: {best.score:.2f} vs {second.score:.2f}，已选择第一名"
    else:
        severity = "ok"
        selected = best
        reason = "自动选择最高相似度推荐地址"

    return AddressSelection(
        original=original,
        candidates=scores,
        selected=selected,
        severity=severity,
        reason=reason,
    )
