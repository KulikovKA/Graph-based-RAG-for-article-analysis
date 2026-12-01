"""Парная оценка SCV2 по закреплённой разметке без генеративного оценщика."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GOLD = (
    ROOT.parent
    / "Graph-RAG-news-analytics-system-RESEARCH"
    / "reports/retrieval/benchmark_3a5_2/questions_draft.jsonl"
)
RUSSIAN = ROOT / "tests/fixtures/scv2_russian_questions.json"
GOLD_SHA256 = "2533e252f1d2654689034494a6b96f8aa68ed33821fe5e8b2573768150f67124"
EXPECTED_IDS = [
    f"3A52-{group}{number:02d}"
    for group, count in (("A", 8), ("B", 7), ("C", 10), ("D", 5))
    for number in range(1, count + 1)
]


def load_pairs(gold_path: Path, russian_path: Path, expected_sha: str = GOLD_SHA256):
    raw = gold_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("SHA-256 исходной разметки не совпадает")
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    translations = json.loads(russian_path.read_text(encoding="utf-8"))
    if [row["question_id"] for row in rows] != EXPECTED_IDS or set(translations) != set(
        EXPECTED_IDS
    ):
        raise ValueError("Состав вопросов или русских пар не совпадает с закреплённым набором")
    pairs = []
    for row in rows:
        qid = row["question_id"]
        docs = row["document_contributions"]
        if (
            row["category"] != qid[5]
            or not isinstance(docs, dict)
            or not docs
            or row["required_document_count"] != len(docs)
        ):
            raise ValueError(f"Некорректная разметка документов: {qid}")
        if (
            not isinstance(translations[qid], str)
            or not translations[qid].strip()
            or not re.search(r"[А-Яа-яЁё]", translations[qid])
            or not row["question"].strip()
        ):
            raise ValueError(f"Пустая формулировка: {qid}")
        pairs.append(
            {
                "id": qid,
                "group": row["category"],
                "en": row["question"],
                "ru": translations[qid],
                "gold": set(docs),
            }
        )
    return pairs


def score(paths, gold, k, *, evidence_only=False):
    if not gold or k < 1:
        raise ValueError("Нужны непустая разметка и положительный K")
    found = set()
    first = None
    for rank, path in enumerate(paths[:k], 1):
        documents = (
            {window.document_id for window in path.evidence}
            if evidence_only
            else set(path.document_ids)
        )
        matches = documents & gold
        if matches and first is None:
            first = rank
        found.update(matches)
    return {
        "recall": len(found) / len(gold),
        "mrr": 1 / first if first else 0.0,
        "hit_rate": float(first is not None),
    }


class RSSSampler:
    """Пиковый RSS процесса за интервал, включая уже загруженные модели."""

    def __init__(self):
        import psutil

        self.process = psutil.Process(os.getpid())
        self.peak = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self):
        while not self.stop.wait(0.01):
            self.peak = max(self.peak, self.process.memory_info().rss)

    def __enter__(self):
        self.peak = self.process.memory_info().rss
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.peak = max(self.peak, self.process.memory_info().rss)
        self.stop.set()
        self.thread.join()


async def evaluate(pairs, search, translator, k=5):
    results = {mode: [] for mode in ("en", "ru")}
    identities = []
    for pair in pairs:
        for mode in ("en", "ru"):
            error_code = None
            result = None
            language = None
            with RSSSampler() as rss:
                start = time.perf_counter()
                try:
                    prepared = await translator.prepare(pair[mode])
                except Exception as exc:
                    if (
                        mode != "ru"
                        or getattr(exc, "code", None) != "TRANSLATION_VALIDATION_FAILED"
                    ):
                        raise
                    error_code = "TRANSLATION_VALIDATION_FAILED"
                else:
                    language = prepared.language
                    if (mode == "en" and language != "en") or (
                        mode == "ru" and language not in {"ru", "mixed"}
                    ):
                        raise ValueError(f"Неверно определён язык вопроса {pair['id']}: {mode}")
                    result = await search.search(prepared.search_text)
                elapsed = time.perf_counter() - start
            paths = result.paths if result is not None else []
            metrics = score(paths, pair["gold"], k)
            evidence_metrics = score(paths, pair["gold"], k, evidence_only=True)
            results[mode].append(
                {
                    "id": pair["id"],
                    "group": pair["group"],
                    "language": language,
                    "error_code": error_code,
                    "latency_seconds": elapsed,
                    "sampled_peak_rss_bytes": rss.peak,
                    **metrics,
                    **{f"evidence_{name}": value for name, value in evidence_metrics.items()},
                }
            )
            if result is None:
                continue
            identity = result.identity
            if hasattr(identity, "model_dump"):
                identity = identity.model_dump()
            elif hasattr(identity, "__dataclass_fields__"):
                from dataclasses import asdict

                identity = asdict(identity)
            if identity not in identities:
                identities.append(identity)
    if len(identities) > 1:
        raise ValueError("Идентичность поискового индекса изменилась во время оценки")
    summary = {}
    for mode, rows in results.items():
        summary[mode] = {}
        for label, selected in (
            ("reviewed_ABC", [r for r in rows if r["group"] in "ABC"]),
            ("diagnostic_D", [r for r in rows if r["group"] == "D"]),
        ):
            summary[mode][label] = {
                "count": len(selected),
                "error_count": sum(r["error_code"] is not None for r in selected),
                **{
                    name: statistics.mean(r[name] for r in selected) if selected else None
                    for name in (
                        "recall",
                        "mrr",
                        "hit_rate",
                        "evidence_recall",
                        "evidence_mrr",
                        "evidence_hit_rate",
                        "latency_seconds",
                    )
                },
                "sampled_peak_rss_bytes": max(
                    (r["sampled_peak_rss_bytes"] for r in selected), default=None
                ),
            }
        summary[mode]["first_call_including_lazy_load_seconds"] = (
            rows[0]["latency_seconds"] if rows else None
        )
    return {
        "k": k,
        "gold_sha256": GOLD_SHA256,
        "russian_questions_sha256": hashlib.sha256(RUSSIAN.read_bytes()).hexdigest(),
        "translation_identity": getattr(translator, "identity", None),
        "identity": identities[0] if identities else None,
        "memory_note": (
            "sampled process RSS; includes previously loaded models; modes share one process"
        ),
        "summary": summary,
        "questions": results,
    }


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--limit", type=int, default=None, help="Число пар от 1 до 29 (по умолчанию 3)"
    )
    group.add_argument("--all", action="store_true", help="Явно запустить все 30 пар")
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args(argv)
    if args.k < 1 or args.k > 5:
        parser.error("K должен быть от 1 до 5: адаптер возвращает максимум 5 путей")
    if args.limit is not None and not 1 <= args.limit < 30:
        parser.error("--limit должен быть от 1 до 29; для полного набора укажите --all")
    return args


def main(argv=None):
    args = arguments(argv)
    pairs = load_pairs(args.gold, RUSSIAN)
    if not args.all:
        pairs = pairs[: args.limit if args.limit is not None else 3]
    sys.path.insert(0, str(ROOT / "src"))
    from app.integrations.shared_concepts import SharedConceptsSearch
    from app.integrations.translation import TranslationService

    search = SharedConceptsSearch.from_env()
    if search is None:
        raise RuntimeError("Адаптер Shared Concepts V2 не настроен")
    try:
        translator = TranslationService.from_env()
        if not translator.enabled:
            raise RuntimeError("Переводчик не настроен")
        report = asyncio.run(evaluate(pairs, search, translator, args.k))
    finally:
        search.close()
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
