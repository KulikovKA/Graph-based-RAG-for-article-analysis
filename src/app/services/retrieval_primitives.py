"""Чистые примитивы лексического поиска и объединения ранжированных списков."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence

TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _terms(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return [item for item in TOKEN_RE.findall(normalized) if len(item) > 1]


def lexical_scores(query: str, documents: Sequence[str]) -> list[float]:
    """Вычисляет прежние оценки BM25 для каждого документа."""
    query_terms = _terms(query)
    tokenized = [_terms(document) for document in documents]
    if not tokenized:
        return []
    average_length = sum(map(len, tokenized)) / len(tokenized) or 1.0
    document_frequency = Counter(term for doc in tokenized for term in set(doc))
    scores: list[float] = []
    for tokens in tokenized:
        frequencies = Counter(tokens)
        length = len(tokens)
        score = 0.0
        for term in query_terms:
            frequency = frequencies[term]
            if not frequency:
                continue
            inverse = math.log(1 + (len(tokenized) - document_frequency[term] + 0.5)
                               / (document_frequency[term] + 0.5))
            score += inverse * frequency * 2.2 / (
                frequency + 1.2 * (0.25 + 0.75 * length / average_length)
            )
        scores.append(score)
    return scores


def rrf_contribution(rank: int, k: int, weight: float = 1.0) -> float:
    """Вычисляет вклад позиции в reciprocal rank fusion."""
    return weight / (k + rank)


def fuse_ranked_ids(
    ranked_lists: Sequence[Sequence[str]], *, k: int = 60,
    weights: Sequence[float] | None = None,
) -> list[tuple[str, float]]:
    """Объединяет каналы по ID; повтор в канале учитывается только один раз."""
    if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
        raise ValueError("k must be a positive integer")
    if weights is None:
        weights = [1.0] * len(ranked_lists)
    if len(weights) != len(ranked_lists):
        raise ValueError("weights must match the number of ranked lists")
    if any(
        isinstance(weight, bool) or not isinstance(weight, int | float)
        or not math.isfinite(weight) or weight <= 0
        for weight in weights
    ):
        raise ValueError("weights must be finite positive numbers")
    scores: dict[str, float] = defaultdict(float)
    for ranked, weight in zip(ranked_lists, weights, strict=True):
        seen: set[str] = set()
        for rank, item in enumerate(ranked, start=1):
            if not isinstance(item, str) or not item:
                raise ValueError("IDs must be non-empty strings")
            if item in seen:
                continue
            seen.add(item)
            scores[item] += rrf_contribution(rank, k, weight)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
