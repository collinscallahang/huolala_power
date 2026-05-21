from __future__ import annotations

from .models import AddressScore, AddressSelection
from .text_utils import cosine_similarity, extract_house_tokens, extract_key_phrases, levenshtein_similarity, normalize_text


def address_similarity(original: str, candidate: str) -> AddressScore:
    original_tokens = extract_house_tokens(original)
    candidate_normalized = normalize_text(candidate)
    missing_tokens = [token for token in original_tokens if token not in candidate_normalized]

    edit_score = levenshtein_similarity(original, candidate)
    gram_score = cosine_similarity(original, candidate, n=2)
    score = 0.58 * edit_score + 0.42 * gram_score
    allowed = True
    reason = ""

    if missing_tokens:
        score = min(score, 0.79)
        allowed = False
        reason = "原地址含门牌号/楼号等关键数字信息，推荐地址缺失"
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

    return AddressScore(
        candidate=candidate,
        score=round(max(0.0, min(1.0, score)), 4),
        reason=reason,
        auto_select_allowed=allowed,
    )


def choose_best_address(original: str, candidates: list[str] | tuple[str, ...]) -> AddressSelection:
    scores = tuple(
        sorted(
            (address_similarity(original, candidate) for candidate in candidates if candidate.strip()),
            key=lambda item: item.score,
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
        selected = None
        reason = "推荐地址最高相似度低于 0.5"
    elif best.score < 0.8:
        severity = "suspect"
        selected = None
        reason = "推荐地址最高相似度低于 0.8"
    elif not best.auto_select_allowed:
        severity = "suspect"
        selected = None
        reason = best.reason or "推荐地址缺失关键地址信息"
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
