"""Детерминированные отпечатки выдачи до context packing."""

from typing import Any

from app.scv2.kernel import digest

from .search import FrozenSearch


def fingerprints(result: dict[str, Any]) -> dict[str, Any]:
    trace = result["trace"]

    def hits(rows: list[dict[str, Any]]) -> list[list[Any]]:
        return [
            [r[k] for k in ("id", "document_id", "start", "end", "text_sha256", "score")]
            for r in rows
        ]

    stages: dict[str, Any] = {name: hits(rows) for name, rows in result["channels"].items()}
    if trace:
        paths = trace["paths"]
        stages.update(
            linking=trace["linking"],
            seeds=trace["seeds"],
            bfs=trace["bfs"],
            paths=[[p["path_id"], p["score"], p["base_score"]] for p in paths],
            evidence=[
                [
                    p["path_id"],
                    [
                        [
                            edge["edge"]["key"],
                            src["source_triple_id"],
                            w["window_id"],
                            w["document_id"],
                            w["revision_id"],
                            w["text_sha256"],
                            w["start"],
                            w["end"],
                        ]
                        for edge in p["evidence"]["edges"]
                        for src in edge["source_relations"]
                        for w in src["windows"]
                    ],
                ]
                for p in paths
            ],
        )
    stages["rrf"] = hits(result["rrf"])
    return {
        name: dict(
            count=len(value["candidates"]) if name == "linking" else len(value),
            sha256=digest(value),
        )
        for name, value in stages.items()
    }


def compare(search: FrozenSearch, reference: dict[str, Any]) -> list[str]:
    from app.scv2.import_corpus200 import SOURCE_COMMIT

    from .index import GENERATION

    if (
        reference["generation"] != GENERATION
        or reference["research"] != SOURCE_COMMIT
        or not reference["question"].strip()
    ):
        raise ValueError("Неверная версия эталона")
    failures = []
    for profile in ("hybrid", "hybrid_graph"):
        result = search.search(reference["question"], "en", profile)
        if (
            result["profile"] != profile
            or result["status"] != "ok"
            or result["generation"] != GENERATION
        ):
            raise ValueError("Несовместимый профиль")
        actual = fingerprints(result)
        expected = reference[profile]
        for key in sorted(actual.keys() | expected.keys()):
            if actual.get(key) != expected.get(key):
                failures.append(f"{profile}.{key}")
    return failures
