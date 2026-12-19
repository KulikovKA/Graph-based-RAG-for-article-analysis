"""Перенос fusion из RESEARCH 9ae7ec9 для FROZEN Corpus200."""

from typing import Any

import numpy as np

from app.scv2.kernel import digest


def _windows(paths: Any, cap: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in paths:
        bundle = row["evidence"]
        if not bundle["navigation_valid"] or bundle["status"] != "valid":
            continue
        for edge in bundle["edges"]:
            for source in edge["source_relations"]:
                for window in source["windows"]:
                    if window["status"] != "valid":
                        continue
                    identity = [window[k] for k in ("document_id", "text_sha256", "start", "end")]
                    key = digest(identity)
                    if key not in seen:
                        seen.add(key)
                        results.append(
                            dict(
                                id=key,
                                **{
                                    k: window[k]
                                    for k in ("document_id", "text_sha256", "start", "end", "text")
                                },
                                score=1 / (len(results) + 1),
                            )
                        )
    return results[:cap]


def fuse_batch(streams: Any, fusions: Any, top_limit: int = 100) -> list[list[dict[str, Any]]]:
    """Векторы повторяют порядок сложения MAIN и сортировку ID при равных оценках."""
    ids = sorted({row["document_id"] for stream in streams for row in stream})
    index = {doc: i for i, doc in enumerate(ids)}
    first: dict[str, Any] = {}
    ranks = []
    for stream in streams:
        unique: dict[str, int] = {}
        for row in stream:
            first.setdefault(row["document_id"], row)
            if row["document_id"] not in unique:
                unique[row["document_id"]] = len(unique) + 1
        ranks.append(unique)
    output = []
    for offset in range(0, len(fusions), 32):
        batch = fusions[offset : offset + 32]
        scores = np.zeros((len(batch), len(ids)), dtype=np.float64)
        ks = np.asarray([item[0] for item in batch], dtype=np.float64)[:, None]
        for stream_index, ranking in enumerate(ranks):
            positions = np.fromiter((index[item] for item in ranking), dtype=np.int64)
            rank_values = np.fromiter(ranking.values(), dtype=np.float64)[None, :]
            weights = np.asarray([item[1][stream_index] for item in batch], dtype=np.float64)[
                :, None
            ]
            scores[:, positions] += weights / (ks + rank_values)
        for row in scores:
            order = np.argsort(-row, kind="stable")[:top_limit]
            output.append([dict(first[ids[i]], score=float(row[i])) for i in order])
    return output
