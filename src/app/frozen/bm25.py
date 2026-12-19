"""Чистые примитивы лексического поиска и объединения ранжированных списков."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any

TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _terms(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return [item for item in TOKEN_RE.findall(normalized) if len(item) > 1]


class BM25:
    """MAIN 7cd7465. Статистика по всем чанкам вычисляется один раз на поколение."""

    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        rows = [_terms(row["text"]) for row in chunks]
        self.average_length = sum(map(len, rows)) / len(rows) or 1.0
        self.document_frequency = Counter(term for terms in rows for term in set(terms))
        self.rows = [(Counter(terms), len(terms)) for terms in rows]

    def scores(self, query: str) -> list[float]:
        query_terms = _terms(query)
        scores = []
        for frequencies, length in self.rows:
            score = 0.0
            for term in query_terms:
                frequency = frequencies[term]
                if not frequency:
                    continue
                count = self.document_frequency[term]
                inverse = math.log(1 + (len(self.rows) - count + 0.5) / (count + 0.5))
                score += (
                    inverse
                    * frequency
                    * 2.2
                    / (frequency + 1.2 * (0.25 + 0.75 * length / self.average_length))
                )
            scores.append(score)
        return scores
