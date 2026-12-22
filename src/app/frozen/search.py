"""Два профиля FROZEN. Все чтения выполняются внутри Storage.reader()."""

from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock
from typing import Any
from uuid import UUID

import httpx
import numpy as np
from neo4j.exceptions import Neo4jError, ServiceUnavailable, SessionExpired

from app.h4.cpu import CPU
from app.h4.translation import translate
from app.scv2.import_corpus200 import FINGERPRINT, HASHES, NAMESPACE, SOURCE_GENERATION
from app.scv2.storage import Storage

from .index import GENERATION, Corpus
from .kernels.contexts import QueryContexts
from .kernels.entity_linking_v2 import EntityLinkerV2, LinkingPolicy
from .kernels.evidence_extraction import _DOCUMENT_QUERY, extract_evidence
from .kernels.fusion import _windows, fuse_batch
from .kernels.graph_retrieval import GraphRetriever, SharedConceptsGeneration, TraversalLimits
from .kernels.path_reranking import rerank_paths
from .kernels.retrieval_types import RetrievalResult, Seed


class GraphUnavailable(RuntimeError):
    """Сбой графового канала без автоматической подмены профиля."""


def ranked(chunks: list[dict[str, Any]], scores: Any, *, dense: bool) -> list[dict[str, Any]]:
    ordered = sorted(
        zip(chunks, map(float, scores), strict=True), key=lambda p: (-p[1], p[0]["id"])
    )
    return [
        dict(row, score=value) for row, value in ordered if (value >= 0.80 if dense else value > 0)
    ][:200]


class SingleEncoder:
    """COMP-RET-011 кодирует каждую строку отдельно даже для списка."""

    def __init__(self, cpu: CPU) -> None:
        self.cpu = cpu

    def encode(self, texts: list[str]) -> np.ndarray[Any, Any]:
        return np.concatenate([self.cpu.embed([s]) for s in texts])


def traversal(
    graph: Any,
    seeds: list[Seed],
    docs: dict[str, dict[str, Any]],
    lineage: frozenset[str] = frozenset(),
) -> tuple[RetrievalResult, dict[str, dict[str, Any]]]:
    if graph.namespace != NAMESPACE:
        raise ValueError("Чужой namespace")
    generation = SharedConceptsGeneration(SOURCE_GENERATION, HASHES["catalog.json"], lineage)
    bfs = GraphRetriever(graph.driver, namespace=NAMESPACE, generation=generation)
    limits = TraversalLimits(
        max_hops=5,
        max_neighbors=50,
        max_relationships=1000,
        max_candidates=200,
        max_seeds=32,
        timeout_seconds=10,
    )
    with graph.driver.session(database=graph.database, default_access_mode="READ") as session:
        with session.begin_transaction(timeout=limits.timeout_seconds) as tx:
            raw = bfs._retrieve(tx, seeds, limits, seed_fair=False, mode="A", measure=True)
            if raw["graph_fingerprint"] != FINGERPRINT:
                raise ValueError("Чужой граф")
            keys = sorted(
                {
                    edge["document_id"]
                    for p in raw["paths"]
                    for edge in p["edges"]
                    if edge["type"] == "RELEX_REL" and edge["document_id"] is not None
                }
            )
            documents = {}
            for record in tx.run(_DOCUMENT_QUERY, namespace=NAMESPACE, document_ids=keys):
                doc = record["document"]
                did = doc["document_id"]
                if (
                    did in documents
                    or did not in docs
                    or doc["text_sha256"] != docs[did]["text_hash"]
                    or doc["revision_id"] != docs[did]["source_revision"]
                ):
                    raise ValueError("Несогласованная ревизия evidence")
                documents[did] = doc
            if set(documents) != set(keys):
                raise ValueError("Отсутствует документ evidence")
    return raw, documents


def graph_channel(
    text: str,
    graph: Any,
    docs: dict[str, dict[str, Any]],
    linked: dict[str, Any],
    lineage: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    seeds = linked["seeds"][:32]
    raw, documents = traversal(graph, seeds, docs, lineage)
    evidence = extract_evidence(
        raw["paths"], documents, namespace=NAMESPACE, graph_fingerprint=FINGERPRINT
    )
    if any(
        edge["edge"]["type"] == "RELEX_REL" and edge["status"] != "valid"
        for bundle in evidence
        for edge in bundle["edges"]
    ):
        raise ValueError("Нарушена целостность evidence")
    ranking = rerank_paths(text, raw, evidence, seeds, policy="C", top_k=100)
    windows = _windows(ranking["paths"][:50], 200)
    trace = dict(
        linking=linked,
        seeds=seeds,
        paths=ranking["paths"],
        excluded=ranking["excluded"],
        bfs=[p["path_id"] for p in raw["paths"]],
        diagnostics=raw["diagnostics"],
    )
    return windows, trace


class FrozenSearch:
    def __init__(
        self,
        storage: Storage,
        cpu: CPU,
        *,
        docker: bool = True,
        degraded_a0: bool = False,
        initial_only: bool = False,
    ) -> None:
        self.storage = storage
        self.initial_only = initial_only
        self.loaded_generation: UUID | None = None
        self.cpu = cpu
        self.docker = docker
        self.degraded_a0 = degraded_a0
        self.lock = RLock()
        self.index: Corpus | None = None
        self.linker: EntityLinkerV2 | None = None

    def _graph(self, text: str, session: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        assert self.index is not None
        try:
            if self.linker is None:
                if not self.initial_only:
                    counts, checksum = self.storage.graph.digest()
                    if (
                        counts != self.index.manifest["counts"]
                        or checksum != self.index.manifest["graph_digest"]
                    ):
                        raise ValueError("Граф не соответствует manifest")
                tokenizer = type(self.cpu.tokenizer).from_str(self.cpu.tokenizer.to_str())
                tokenizer.no_truncation()
                self.linker = EntityLinkerV2(
                    self.index.entities(session, self.storage.vectors),
                    QueryContexts(tokenizer),
                    encoder=SingleEncoder(self.cpu),
                    namespace=NAMESPACE,
                )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (502, 503, 504):
                raise
            raise GraphUnavailable("Qdrant:unavailable") from exc
        except (ServiceUnavailable, SessionExpired, ConnectionError, TimeoutError) as exc:
            raise GraphUnavailable("Neo4j:" + type(exc).__name__) from exc
        except (httpx.NetworkError, httpx.TimeoutException) as exc:
            raise GraphUnavailable("Qdrant:" + type(exc).__name__) from exc
        try:
            analysis = self.cpu.ner.analyze(text)
        except (TimeoutError, ConnectionError) as exc:
            raise GraphUnavailable("E3:" + type(exc).__name__) from exc
        try:
            linked = self.linker.link(analysis, LinkingPolicy(0.80, 0.50, 10))
        except (TimeoutError, ConnectionError) as exc:
            raise GraphUnavailable("C1:" + type(exc).__name__) from exc
        try:
            rows, trace = graph_channel(
                text, self.storage.graph, self.index.docs, linked, self.index.lineage
            )
        except Neo4jError as exc:
            if exc.code not in (
                "Neo.TransientError.General.DatabaseUnavailable",
                "Neo.ClientError.Transaction.TransactionTimedOut",
                "Neo.TransientError.Transaction.TransactionTimedOut",
            ):
                raise
            raise GraphUnavailable("Neo4j:unavailable") from exc
        except (ServiceUnavailable, SessionExpired, TimeoutError, ConnectionError) as exc:
            raise GraphUnavailable(type(exc).__name__) from exc
        return rows, dict(trace, analysis=analysis)

    def search(
        self, question: str, language: str, profile: str, *, allow_hybrid: bool = False
    ) -> dict[str, Any]:
        with self.operation(question, language, profile, allow_hybrid=allow_hybrid) as (_, result):
            return result

    def translation(self, question: str, language: str) -> dict[str, Any]:
        return translate(question, language, docker=self.docker, degraded=self.degraded_a0)

    @contextmanager
    def reader(
        self, profile: str, expected_generation: UUID | None = None,
    ) -> Iterator[tuple[UUID, Any]]:
        if profile not in ("hybrid", "hybrid_graph"):
            raise ValueError("Неизвестный профиль")
        with self.lock, self.storage.reader() as (generation, session):
            if expected_generation is not None and generation != expected_generation:
                raise ValueError("Ожидалась другая generation")
            if self.initial_only and str(generation) != GENERATION:
                raise ValueError("Ожидается staged Corpus200")
            yield generation, session

    def rank(
        self, session: Any, generation: UUID, mt: dict[str, Any],
        profile: str, *, allow_hybrid: bool,
    ) -> dict[str, Any]:
        """Ранжирование под удерживаемой блокировкой reader."""
        text = mt["text"]
        if self.index is None or generation != self.loaded_generation:
            self.index = Corpus(session, self.storage.vectors)
            self.linker = None
            self.loaded_generation = generation
        index = self.index
        dense = ranked(index.chunks, index.matrix @ self.cpu.embed([text])[0], dense=True)
        actual = profile
        reason = None
        trace: dict[str, Any] = {}
        if profile == "hybrid_graph":
            try:
                first, trace = self._graph(text, session)
            except GraphUnavailable as exc:
                if not allow_hybrid:
                    raise
                actual, reason = "hybrid", str(exc)
        if actual == "hybrid":
            first = ranked(index.chunks, index.lexical.scores(text), dense=False)
        weight = 0.25 if actual == "hybrid_graph" else 1.0
        (rows,) = fuse_batch([first, dense], [(30, (weight, 1.0))], len(index.docs))
        channels = {"graph" if actual == "hybrid_graph" else "bm25": first, "dense": dense}
        return dict(
            generation=str(generation),
            requested=profile,
            profile=actual,
            status="degraded" if reason else "ok",
            graph_failure=reason,
            translation=mt,
            channels=channels,
            trace=trace,
            rrf=rows,
            mapping={row["document_id"]: index.mapping(row["document_id"]) for row in rows},
        )

    @contextmanager
    def operation(
        self,
        question: str,
        language: str,
        profile: str,
        *,
        allow_hybrid: bool = False,
        expected_generation: UUID | None = None,
    ) -> Iterator[tuple[Any, dict[str, Any]]]:
        with self.reader(profile, expected_generation) as (generation, session):
            mt = self.translation(question, language)
            yield session, self.rank(session, generation, mt, profile, allow_hybrid=allow_hybrid)
