"""Compact deterministic baseline and typed reranking result records."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.domain.evidence import CandidateEvidence
from app.services.retrieval_primitives import TOKEN_RE as TOKEN_RE
from app.services.retrieval_primitives import _terms as _terms
from app.services.retrieval_primitives import lexical_scores as lexical_scores


@dataclass(frozen=True)
class RankedCandidate:
    candidate: CandidateEvidence
    score: float


def _ordered(
    candidates: Sequence[CandidateEvidence], scores: Sequence[float], limit: int
) -> tuple[RankedCandidate, ...]:
    if len(scores) != len(candidates) or any(not math.isfinite(float(value)) for value in scores):
        raise ValueError("reranker returned invalid scores")
    ranked = [RankedCandidate(item, float(score))
              for item, score in zip(candidates, scores, strict=True)]
    ranked.sort(key=lambda item: (
        -item.score, item.candidate.source, item.candidate.external_id,
        str(item.candidate.document_id), str(item.candidate.chunk_id),
    ))
    return tuple(ranked[:limit])


def _validate_request(query: str, limit: int) -> None:
    if not query.strip() or not 1 <= limit <= 15:
        raise ValueError("query and a limit from 1 to 15 are required")


def rank_candidates_bm25(
    query: str, candidates: Sequence[CandidateEvidence], *, limit: int = 12
) -> tuple[RankedCandidate, ...]:
    """Explicit no-model baseline/fallback; the selected production scorer is Qwen."""
    _validate_request(query, limit)
    if not candidates:
        return ()
    texts = [f"{item.title}\n{item.section}\n{item.text}" for item in candidates]
    return _ordered(candidates, lexical_scores(query, texts), limit)


async def rerank_candidates(
    query: str,
    candidates: Sequence[CandidateEvidence],
    *,
    score_documents: Callable[[str, list[str]], Awaitable[Sequence[float]]],
    limit: int = 12,
) -> tuple[RankedCandidate, ...]:
    """Apply the configured Qwen cross-encoder and deterministic tie-breaks."""
    _validate_request(query, limit)
    if not candidates:
        return ()
    texts = [f"{item.title}\n{item.section}\n{item.text}" for item in candidates]
    scores = list(await score_documents(query, texts))
    return _ordered(candidates, scores, limit)
