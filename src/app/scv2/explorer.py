"""Чтение Explorer из опубликованной SCV2 и сохранённых run snapshots."""

import asyncio
import hmac
import json
import os
import struct
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID

from neo4j import GraphDatabase
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes.graph import _snapshot
from app.domain.contracts import EvidenceV1, SourceV1
from app.domain.explorer import (
    DocumentView,
    ExplorerEdge,
    ExplorerNode,
    GraphScope,
    Scope,
    ScopeNotFound,
    SearchPage,
    SubgraphPage,
    VersionConflict,
)
from app.domain.external_ids import canonical_external_id
from app.scv2 import schema
from app.scv2.database import text_hash as _text_hash
from app.scv2.graph import DIRECTIONS, LABELS, GraphStore
from app.scv2.kernel import digest as _digest
from app.scv2.publication import published
from app.scv2.storage import Storage
from app.storage.models import (
    AnalysisRun,
    DocumentRevision,
    EvidenceChunk,
    IndexMember,
    RunEvidence,
    SourceDocument,
)
from app.storage.repositories import OwnedRepository

text_hash = cast(Callable[[str], str], _text_hash)
digest = cast(Callable[[Any], str], _digest)


def evidence_ref(
    version: str, position: int, chunk: EvidenceChunk, start: int, end: int, secret: bytes
) -> UUID:
    # UUID содержит адрес среза и MAC. Нет состояния процесса или новой таблицы.
    address = struct.pack(">IHH", position, start, end)
    tag = hmac.digest(secret, version.encode() + chunk.id.bytes + address, "sha256")[:8]
    return UUID(bytes=address + tag)


class PublishedView:
    def __init__(
        self,
        db: Session,
        tx: Any,
        version: str,
        manifest: dict[str, Any],
        lineage: frozenset[str],
        secret: bytes,
    ) -> None:
        self.db, self.tx, self.version, self.secret = db, tx, version, secret
        self.ns, self.fingerprint = manifest["graph_namespace"], manifest["graph_fingerprint"]
        self.lineage = lineage | {version}
        self.config = manifest["config_hash"]
        self.generation = UUID(version)
        self._sources: dict[str, tuple[SourceV1, str, dict[str, Any]]] = {}
        self._chunks: dict[str, list[tuple[int, EvidenceChunk]]] = {}

    def query(self, query: str, **params: Any) -> list[dict[str, Any]]:
        return [r.data() for r in self.tx.run(query, ns=self.ns, fp=self.fingerprint, **params)]

    def source(self, did: str) -> tuple[SourceV1, str, dict[str, Any]]:
        if did in self._sources:
            return self._sources[did]
        row = (
            self.db.execute(select(schema.document).where(schema.document.c.source_id == did))
            .mappings()
            .one()
        )
        rev = self.db.get(DocumentRevision, row["revision_id"])
        doc = self.db.get(SourceDocument, row["document_id"])
        if rev is None or doc is None:
            raise ValueError("Нет ревизии в поколении")
        membership = self.db.scalar(
            select(IndexMember).where(
                IndexMember.generation_id == self.generation,
                IndexMember.document_id == doc.id,
                IndexMember.revision_id == rev.id,
            )
        )
        payload = rev.normalized_json
        (section,) = payload["sections"]
        text = section["text"]
        if (
            membership is None
            or rev.document_id != doc.id
            or doc.external_id != did
            or section["name"] != "abstract"
            or text_hash(text) != row["text_hash"]
            or row["source_revision"] != "sha256:" + row["text_hash"]
            or digest(payload) != rev.content_hash
            or payload["external_id"] != did
            or payload["source"] != "openalex"
            or canonical_external_id("openalex", did) != did
        ):
            raise ValueError("Несогласованная ревизия")
        result = (
            SourceV1(
                document_id=doc.id,
                revision_id=rev.id,
                title=payload["title"],
                kind=payload["kind"],
                url="https://openalex.org/" + did,
                publication_date=payload.get("publication_date"),
                evidence_ids=[],
            ),
            text,
            dict(row),
        )
        self._sources[did] = result
        return result

    def chunks(self, did: str) -> list[tuple[int, EvidenceChunk]]:
        if did in self._chunks:
            return self._chunks[did]
        result = [
            (position, chunk)
            for position, chunk in self.db.execute(
                select(schema.chunk.c.position, EvidenceChunk)
                .join(EvidenceChunk, EvidenceChunk.id == schema.chunk.c.chunk_id)
                .where(schema.chunk.c.source_document_id == did)
                .order_by(EvidenceChunk.section_start, EvidenceChunk.ordinal)
            )
        ]
        self._chunks[did] = result
        return result

    def windows(self, did: str, windows: list[dict[str, Any]]) -> list[UUID]:
        source, text, mapping = self.source(did)
        rows = self.chunks(did)
        positions = {c.id: pos for pos, c in rows}
        chunks = [c for _, c in rows]
        if any(c.revision_id != source.revision_id or c.section != "abstract" for c in chunks):
            raise ValueError("Чужой chunk")
        ids = []
        for window in windows:
            if (
                window.get("document_id", did) != did
                or window.get("revision_id", mapping["source_revision"])
                != mapping["source_revision"]
                or window.get("text_sha256", mapping["text_hash"]) != mapping["text_hash"]
            ):
                raise ValueError("Чужое окно")
            start, end = window["start"], window["end"]
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(text)
                or window["text"] != text[start:end]
            ):
                raise ValueError("Неверные offsets")
            cursor = start
            for c in chunks:
                a, b = c.section_start, c.section_end
                if b <= cursor or a >= end:
                    continue
                if (
                    not 0 <= a < b <= len(text)
                    or c.text != text[a:b]
                    or text_hash(c.text) != c.hash
                    or text[cursor:a].strip()
                ):
                    raise ValueError("Несогласованный chunk")
                lo, hi = max(a, cursor), min(b, end)
                ids.append(
                    evidence_ref(self.version, positions[c.id], c, lo - a, hi - a, self.secret)
                )
                cursor = hi
                if cursor == end:
                    break
            if text[cursor:end].strip() or cursor == start:
                raise ValueError("Нет chunk для окна")
        return list(dict.fromkeys(ids))

    def evidence(self, eid: UUID) -> EvidenceV1 | None:
        position, start, end = struct.unpack(">IHH", eid.bytes[:8])
        if position > 2**31 - 1 or start >= end:
            return None
        row = self.db.execute(
            select(schema.chunk.c.source_document_id, EvidenceChunk)
            .join(EvidenceChunk, EvidenceChunk.id == schema.chunk.c.chunk_id)
            .where(schema.chunk.c.position == position)
        ).one_or_none()
        if row is None:
            return None
        did, chunk = row
        if not 0 <= start < end <= len(chunk.text) or not hmac.compare_digest(
            evidence_ref(self.version, position, chunk, start, end, self.secret).bytes,
            eid.bytes,
        ):
            return None
        source, text, _ = self.source(did)
        if (
            chunk.revision_id != source.revision_id
            or chunk.section != "abstract"
            or chunk.text != text[chunk.section_start : chunk.section_end]
            or text_hash(chunk.text) != chunk.hash
        ):
            raise ValueError("Несогласованный chunk")
        return EvidenceV1(
            evidence_id=eid,
            document_id=source.document_id,
            revision_id=source.revision_id,
            chunk_id=chunk.id,
            section=chunk.section,
            span_start=start,
            span_end=end,
            quoted_span=chunk.text[start:end],
            source_url=source.url,
        )

    def project_node(self, label: str, p: dict[str, Any]) -> ExplorerNode:
        if p["namespace"] != self.ns or p["fingerprint"] != self.fingerprint:
            raise ValueError("Чужой граф")
        if label == "RELEXConcept":
            version = self.db.scalar(
                select(schema.version.c.version).where(
                    schema.version.c.concept_id == p["concept_id"]
                )
            )
            if (
                p["generation"] not in self.lineage
                or p["config_hash"] != self.config
                or version != p["version"]
                or p["factual"] is not False
                or p["key"] != self.ns + ":" + p["concept_id"]
            ):
                raise ValueError("Чужая версия концепта")
            return ExplorerNode(id=p["key"], type="SharedConcept", label=p["name"][:512])
        source, _, mapping = self.source(p["document_id"])
        if p["revision_id"] != mapping["source_revision"]:
            raise ValueError("Чужая ревизия узла")
        if label == "RELEXDocument":
            if (
                p["key"] != self.ns + ":" + p["document_id"]
                or p["text_sha256"] != mapping["text_hash"]
            ):
                raise ValueError("Чужой документ")
            return ExplorerNode(
                id=p["key"],
                type="ScientificWork",
                label=source.title[:512],
                document_id=source.document_id,
                revision_id=source.revision_id,
            )
        if label != "RELEXEntity" or p["key"] != self.ns + ":" + p["entity_id"]:
            raise ValueError("Неизвестный узел")
        entity = self.db.execute(
            select(schema.entity.c.revision_id).where(schema.entity.c.entity_id == p["entity_id"])
        ).scalar_one()
        if entity != source.revision_id:
            raise ValueError("Чужая сущность")
        return ExplorerNode(
            id=p["key"],
            type="Entity",
            label=p["name"][:512],
            document_id=source.document_id,
            revision_id=source.revision_id,
        )

    def node(self, key: str) -> ExplorerNode | None:
        rows = self.query(
            "MATCH (n {namespace:$ns, fingerprint:$fp, key:$key}) "
            "RETURN labels(n)[0] AS label, properties(n) AS p LIMIT 2",
            key=key,
        )
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError("Повтор ключа")
        return self.project_node(**rows[0])

    def search(self, q: str, offset: int, limit: int) -> SearchPage:
        rows = self.query(
            "MATCH (n {namespace:$ns, fingerprint:$fp}) "
            "WHERE (n:RELEXDocument OR n:RELEXEntity OR n:RELEXConcept) AND "
            "(toLower(coalesce(n.name,n.title,'')) CONTAINS $q OR "
            "any(a IN coalesce(n.aliases,[]) WHERE toLower(a) CONTAINS $q)) "
            "RETURN labels(n)[0] AS label, properties(n) AS p "
            "ORDER BY n.key SKIP $offset LIMIT $limit",
            q=q.strip().lower(),
            offset=offset,
            limit=limit + 1,
        )
        nodes, sources = [], []
        for row in rows[:limit]:
            item = self.project_node(**row)
            if row["label"] == "RELEXDocument":
                sources.append(self.source(row["p"]["document_id"])[0])
            else:
                nodes.append(item)
        return SearchPage(nodes=nodes, documents=sources, more=len(rows) > limit)

    def document(self, did: UUID, rid: UUID) -> DocumentView | None:
        source_id = self.db.scalar(
            select(schema.document.c.source_id).where(
                schema.document.c.document_id == did, schema.document.c.revision_id == rid
            )
        )
        if source_id is None:
            return None
        source, text, _ = self.source(source_id)
        root = self.node(self.ns + ":" + source_id)
        if root is None:
            raise ValueError("Нет проекции документа")
        rows = self.query(
            "MATCH (d:RELEXDocument {key:$key, namespace:$ns, fingerprint:$fp})"
            "-[:RELEX_MENTIONS]->(n:RELEXEntity {namespace:$ns, fingerprint:$fp}) "
            "RETURN labels(n)[0] AS label, properties(n) AS p ORDER BY n.key LIMIT 19",
            key=root.id,
        )
        ids = []
        for position, chunk in self.chunks(source_id)[:20]:
            if (
                chunk.revision_id != rid
                or chunk.section != "abstract"
                or not 0 <= chunk.section_start < chunk.section_end <= len(text)
                or chunk.text != text[chunk.section_start : chunk.section_end]
                or text_hash(chunk.text) != chunk.hash
            ):
                raise ValueError("Несогласованный chunk документа")
            ids.append(evidence_ref(self.version, position, chunk, 0, len(chunk.text), self.secret))
        nodes = [root, *(self.project_node(**row) for row in rows)]
        if any(node.revision_id != rid for node in nodes):
            raise ValueError("Чужая ревизия документа")
        return DocumentView(source=source.model_copy(update={"evidence_ids": ids}), nodes=nodes)

    def edge(self, row: dict[str, Any]) -> ExplorerEdge:
        p, kind = row["p"], row["kind"]
        if p["namespace"] != self.ns or p["fingerprint"] != self.fingerprint:
            raise ValueError("Чужое ребро")
        ids: list[UUID] = []
        semantic = kind == "HAS_SHARED_CONCEPT"
        if semantic:
            if (
                any(
                    p.get(flag) is not False
                    for flag in ("factual", "identity", "fact_inheritance_allowed")
                )
                or p["generation"] not in self.lineage
                or p["config_hash"] != self.config
                or p.get("requires_review") is True
                or str(p.get("review_status", "")).upper() in {"REVIEW", "REJECT", "SUSPICIOUS"}
            ):
                raise ValueError("Недопустимый переход")
        elif kind == "RELEX_REL":
            fact = json.loads(p["source_relation_json"])
            head_ids = {
                o["entity_id"] for o in json.loads(row["head_props"]["source_offsets_json"])
            }
            tail_ids = {
                o["entity_id"] for o in json.loads(row["tail_props"]["source_offsets_json"])
            }
            if (
                p["factual"] is not True
                or fact["triple_id"] != p["triple_id"]
                or fact["document_id"] != p["document_id"]
                or fact["relation_type"] != p["relation_type"]
                or fact["head_id"] not in head_ids
                or fact["tail_id"] not in tail_ids
            ):
                raise ValueError("Несогласованный факт")
            ids = self.windows(p["document_id"], fact["evidence"])
        elif kind == "RELEX_MENTIONS":
            offsets = json.loads(row["tail_props"]["source_offsets_json"])
            ids = self.windows(
                p["document_id"],
                [dict(start=o["start"], end=o["end"], text=o["surface_text"]) for o in offsets],
            )
        else:
            raise ValueError("Неизвестное ребро")
        if not semantic and not ids:
            raise ValueError("Нет evidence")
        return ExplorerEdge(
            id=p["key"],
            source=row["head"],
            target=row["tail"],
            type=kind,
            kind="semantic" if semantic else "factual",
            evidence_ids=ids[:40],
            relation_type=p.get("relation_type") if kind == "RELEX_REL" else None,
        )

    def neighbors(
        self, key: str, edge_type: str | None, offset: int, limit: int
    ) -> SubgraphPage | None:
        root = self.node(key)
        if root is None:
            return None
        rows = self.query(
            "MATCH (n {namespace:$ns, fingerprint:$fp,key:$key})"
            "-[r:RELEX_REL|RELEX_MENTIONS|HAS_SHARED_CONCEPT]-"
            "(other {namespace:$ns,fingerprint:$fp}) "
            "WHERE r.namespace=$ns AND r.fingerprint=$fp AND ($kind IS NULL OR type(r)=$kind) "
            "RETURN type(r) AS kind, properties(r) AS p, startNode(r).key AS head, "
            "endNode(r).key AS tail, properties(startNode(r)) AS head_props, "
            "properties(endNode(r)) AS tail_props, "
            "labels(other)[0] AS label, properties(other) AS other "
            "ORDER BY r.key SKIP $offset LIMIT $limit",
            key=key,
            kind=edge_type,
            offset=offset,
            limit=limit + 1,
        )
        nodes = {key: root}
        edges: list[ExplorerEdge] = []
        evidence: set[UUID] = set()
        for row in rows[:limit]:
            other = self.project_node(row["label"], row["other"])
            p = row["p"]
            if row["kind"] in {"RELEX_REL", "RELEX_MENTIONS"}:
                source, _, mapping = self.source(p["document_id"])
                if (
                    root.revision_id != source.revision_id
                    or other.revision_id != source.revision_id
                    or p.get("revision_id", mapping["source_revision"])
                    != mapping["source_revision"]
                ):
                    raise ValueError("Чужая ревизия ребра")
                if row["kind"] == "RELEX_REL" and (
                    row["head"] != self.ns + ":" + p["head_id"]
                    or row["tail"] != self.ns + ":" + p["tail_id"]
                ):
                    raise ValueError("Чужие endpoints")
            else:
                concept = root if root.type == "SharedConcept" else other
                entity = other if root.type == "SharedConcept" else root
                version = self.db.scalar(
                    select(schema.version.c.version).where(
                        schema.version.c.concept_id == p["concept_id"]
                    )
                )
                fingerprint = self.db.scalar(
                    select(schema.entity.c.fingerprint).where(
                        schema.entity.c.entity_id == p["entity_id"]
                    )
                )
                _, _, mapping = self.source(p["document_id"])
                if (
                    concept.id != row["tail"]
                    or entity.id != row["head"]
                    or concept.id != self.ns + ":" + p["concept_id"]
                    or entity.id != self.ns + ":" + p["entity_id"]
                    or version != p["concept_version"]
                    or fingerprint != p["profile_fingerprint"]
                    or entity.revision_id != mapping["revision_id"]
                ):
                    raise ValueError("Чужое membership")
            edge = self.edge(row)
            if len(evidence | set(edge.evidence_ids)) > 40:
                if not edges:
                    raise ValueError("Слишком много evidence ребра")
                break
            evidence.update(edge.evidence_ids)
            nodes[other.id] = other
            edges.append(edge)
        return SubgraphPage(nodes=list(nodes.values()), edges=edges, more=len(rows) > len(edges))


class RunView:
    def __init__(self, db: Session, run: AnalysisRun) -> None:
        self.db, self.run = db, run
        snapshot = _snapshot(db, run)
        self.nodes = {n["id"]: ExplorerNode.model_validate(n) for n in snapshot["nodes"]}
        self.edges = [
            ExplorerEdge.model_validate(
                dict(
                    e,
                    kind="semantic"
                    if e["type"]
                    in {"HAS_FEATURE", "RELATED_TO", "SIMILAR_TO", "HAS_SHARED_CONCEPT"}
                    else "factual",
                )
            )
            for e in snapshot["edges"]
        ]
        self.sources = [
            SourceV1.model_validate(s)
            for s in (run.evidence_snapshot_json or {}).get("sources", [])
        ]

    def node(self, key: str) -> ExplorerNode | None:
        node = self.nodes.get(key)
        return node.model_copy(update={"evidence_ids": node.evidence_ids[:40]}) if node else None

    def search(self, q: str, offset: int, limit: int) -> SearchPage:
        items = sorted(
            [
                (n.id, n)
                for n in self.nodes.values()
                if n.document_id is None and q.casefold() in n.label.casefold()
            ]
            + [(str(s.document_id), s) for s in self.sources if q.casefold() in s.title.casefold()],
            key=lambda pair: pair[0],
        )
        page: list[ExplorerNode | SourceV1] = []
        evidence: set[UUID] = set()
        for _, item in items[offset : offset + limit]:
            ids = item.evidence_ids[:40]
            if len(evidence | set(ids)) > 40:
                break
            page.append(item.model_copy(update={"evidence_ids": ids}))
            evidence.update(ids)
        return SearchPage(
            nodes=[n for n in page if isinstance(n, ExplorerNode)],
            documents=[s for s in page if isinstance(s, SourceV1)],
            more=len(items) > offset + len(page),
        )

    def document(self, did: UUID, rid: UUID) -> DocumentView | None:
        source = next(
            (s for s in self.sources if s.document_id == did and s.revision_id == rid), None
        )
        if source is None:
            return None
        ids = source.evidence_ids[:40]
        nodes = [n for n in self.nodes.values() if n.document_id == did and n.revision_id == rid][
            :20
        ]
        return DocumentView(
            source=source.model_copy(update={"evidence_ids": ids}),
            nodes=[
                n.model_copy(update={"evidence_ids": [eid for eid in n.evidence_ids if eid in ids]})
                for n in nodes
            ],
        )

    def evidence(self, eid: UUID) -> EvidenceV1 | None:
        item = self.db.get(RunEvidence, (self.run.id, eid))
        if item is None:
            return None
        chunk = self.db.get(EvidenceChunk, item.chunk_id)
        if (
            chunk is None
            or chunk.revision_id != item.revision_id
            or not 0 <= item.span_start < item.span_end <= len(chunk.text)
            or chunk.text[item.span_start : item.span_end] != item.quoted_span
            or text_hash(chunk.text) != chunk.hash
            or (
                self.run.index_generation_id is not None
                and item.index_generation_id is not None
                and item.index_generation_id != self.run.index_generation_id
            )
            or not any(
                s.document_id == item.document_id
                and s.revision_id == item.revision_id
                and eid in s.evidence_ids
                and s.url == item.source_url
                for s in self.sources
            )
        ):
            raise ValueError("Несогласованный snapshot evidence")
        return EvidenceV1(
            evidence_id=eid,
            document_id=item.document_id,
            revision_id=item.revision_id,
            chunk_id=item.chunk_id,
            section=chunk.section,
            span_start=item.span_start,
            span_end=item.span_end,
            quoted_span=item.quoted_span,
            source_url=item.source_url,
        )

    def neighbors(
        self, key: str, edge_type: str | None, offset: int, limit: int
    ) -> SubgraphPage | None:
        if key not in self.nodes:
            return None
        edges = sorted(
            (
                e
                for e in self.edges
                if key in (e.source, e.target) and (edge_type is None or e.type == edge_type)
            ),
            key=lambda e: e.id,
        )
        page: list[ExplorerEdge] = []
        evidence: set[UUID] = set()
        for edge in edges[offset : offset + limit]:
            ids = edge.evidence_ids[:40]
            if len(evidence | set(ids)) > 40:
                break
            page.append(edge.model_copy(update={"evidence_ids": ids}))
            evidence.update(ids)
        keys = {key} | {k for e in page for k in (e.source, e.target)}
        return SubgraphPage(
            nodes=[self.nodes[k].model_copy(update={"evidence_ids": []}) for k in sorted(keys)],
            edges=page,
            more=len(edges) > offset + len(page),
        )


class SCV2Explorer:
    def __init__(self, storage: Storage, sessions: sessionmaker[Session], secret: bytes) -> None:
        self.storage, self.sessions, self.secret = storage, sessions, secret

    def close(self) -> None:
        self.storage.graph.driver.close()
        self.storage.engine.dispose()

    def _run(self, db: Session, owner: UUID, run_id: UUID | None) -> AnalysisRun | None:
        return OwnedRepository(db).get_run(run_id, owner_id=owner) if run_id else None

    @staticmethod
    def _version(run: AnalysisRun) -> str:
        if run.status != "completed":
            raise ValueError("Run ещё не завершён")
        return str(
            run.index_generation_id
            or (run.evidence_snapshot_json or {}).get("generation_id")
            or (run.config_versions_json or {}).get("graph_projection")
            or "graph-v1"
        )

    def _resolve(
        self, owner: UUID, scope: Scope, run_id: UUID | None, requested: str | None
    ) -> str | None:
        if scope == Scope.RUN:
            with self.sessions() as db:
                run = self._run(db, owner, run_id)
                return self._version(run) if run else None
        with self.storage.reader() as (generation, db):
            manifest, _ = published(db, generation)
            if manifest["graph_namespace"] != self.storage.graph.namespace:
                raise ValueError("Чужой namespace")
            if requested is None or requested == str(generation):
                graph = self.storage.graph
                with graph.driver.session(
                    database=graph.database, default_access_mode="READ"
                ) as neo:
                    with neo.begin_transaction(timeout=1.5) as tx:
                        self._check_projection(tx, manifest)
            return str(generation)

    @staticmethod
    def _check_projection(tx: Any, manifest: dict[str, Any]) -> None:
        # Статические типы позволяют Neo4j читать счётчики без сканирования графа.
        query = " UNION ALL ".join(
            [f"MATCH (n:{label}) RETURN '{label}' AS kind, count(n) AS count" for label in LABELS]
            + [
                f"MATCH ()-[r:{kind}]->() RETURN '{kind}' AS kind, count(r) AS count"
                for kind in DIRECTIONS
            ]
            + [
                "MATCH (n) RETURN 'nodes' AS kind, count(n) AS count",
                "MATCH ()-[r]->() RETURN 'edges' AS kind, count(r) AS count",
            ]
        )
        counts = {r["kind"]: r["count"] for r in tx.run(query)}
        if counts.pop("nodes") != sum(counts.get(label, 0) for label in LABELS) or counts.pop(
            "edges"
        ) != sum(counts.get(kind, 0) for kind in DIRECTIONS):
            raise ValueError("Неизвестный тип в проекции")
        counts = {key: value for key, value in counts.items() if value}
        if counts != manifest["counts"]:
            raise ValueError("Проекция не соответствует manifest")

    async def resolve(
        self, owner: UUID, scope: Scope, run_id: UUID | None, *, requested_version: str | None
    ) -> str | None:
        # SCV2 имеет одну физическую проекцию; старый manifest сам по себе её не восстанавливает.
        return await asyncio.to_thread(self._resolve, owner, scope, run_id, requested_version)

    @contextmanager
    def view(self, scope: GraphScope) -> Iterator[PublishedView | RunView]:
        if scope.scope == Scope.RUN:
            with self.sessions() as db:
                run = self._run(db, scope.owner, scope.run_id)
                if run is None:
                    raise ScopeNotFound
                if self._version(run) != scope.version:
                    raise VersionConflict
                yield RunView(db, run)
            return
        with self.storage.reader() as (generation, db):
            if str(generation) != scope.version:
                raise VersionConflict
            manifest, lineage = published(db, generation)
            graph = self.storage.graph
            if graph.namespace != manifest["graph_namespace"]:
                raise ValueError("Чужой namespace")
            with graph.driver.session(database=graph.database, default_access_mode="READ") as neo:
                with neo.begin_transaction(timeout=1.5) as tx:
                    self._check_projection(tx, manifest)
                    yield PublishedView(db, tx, scope.version, manifest, lineage, self.secret)

    def _operation(self, scope: GraphScope, name: str, *args: Any) -> Any:
        with self.view(scope) as view:
            return getattr(view, name)(*args)

    async def search(self, scope: GraphScope, q: str, offset: int, limit: int) -> SearchPage:
        return await asyncio.to_thread(self._operation, scope, "search", q, offset, limit)

    async def node(self, scope: GraphScope, node_id: str) -> ExplorerNode | None:
        return await asyncio.to_thread(self._operation, scope, "node", node_id)

    async def document(
        self, scope: GraphScope, document_id: UUID, revision_id: UUID
    ) -> DocumentView | None:
        return await asyncio.to_thread(self._operation, scope, "document", document_id, revision_id)

    async def evidence(self, scope: GraphScope, evidence_id: UUID) -> EvidenceV1 | None:
        return await asyncio.to_thread(self._operation, scope, "evidence", evidence_id)

    async def neighbors(
        self, scope: GraphScope, node_id: str, edge_type: str | None, offset: int, limit: int
    ) -> SubgraphPage | None:
        return await asyncio.to_thread(
            self._operation, scope, "neighbors", node_id, edge_type, offset, limit
        )

    def _paths(
        self,
        scope: GraphScope,
        source: str,
        target: str,
        edge_type: str | None,
        max_hops: int,
        max_visits: int,
        max_edges: int,
    ) -> SubgraphPage | None:
        with self.view(scope) as view:
            start, end = view.node(source), view.node(target)
            if start is None or end is None:
                return None
            queue: deque[tuple[ExplorerNode, list[ExplorerNode], list[ExplorerEdge]]] = deque(
                [(start, [start], [])]
            )
            seen = {source}
            visits = edges_read = 0
            truncated = False
            while queue and visits < max_visits and edges_read < max_edges:
                node, nodes, edges = queue.popleft()
                if node.id == target:
                    return SubgraphPage(nodes=nodes, edges=edges, more=truncated)
                if len(edges) >= max_hops:
                    truncated = True
                    continue
                visits += 1
                page = view.neighbors(node.id, edge_type, 0, min(20, max_edges - edges_read))
                assert page is not None
                edges_read += len(page.edges)
                truncated |= page.more
                by_id = {n.id: n for n in page.nodes}
                for edge in page.edges:
                    key = edge.target if edge.source == node.id else edge.source
                    if key in seen:
                        continue
                    if len(seen) >= max_visits:
                        truncated = True
                        continue
                    path_edges = edges + [edge]
                    path_nodes = nodes + [by_id[key]]
                    evidence = {eid for item in path_edges for eid in item.evidence_ids} | {
                        eid for item in path_nodes for eid in item.evidence_ids
                    }
                    if len(evidence) > 40:
                        truncated = True
                        continue
                    seen.add(key)
                    queue.append((by_id[key], path_nodes, path_edges))
            # Цель могла быть обнаружена на последнем разрешённом ребре.
            for node, nodes, edges in queue:
                if node.id == target:
                    return SubgraphPage(nodes=nodes, edges=edges, more=truncated)
            return SubgraphPage(nodes=[], edges=[], more=truncated or bool(queue))

    async def paths(
        self,
        scope: GraphScope,
        source: str,
        target: str,
        edge_type: str | None,
        max_hops: int,
        max_visits: int,
        max_edges: int,
    ) -> SubgraphPage | None:
        return await asyncio.to_thread(
            self._paths, scope, source, target, edge_type, max_hops, max_visits, max_edges
        )

    def _conversation_allowed(
        self, owner: UUID, conversation_id: UUID, run_id: UUID | None
    ) -> bool:
        with self.sessions() as db:
            if OwnedRepository(db).conversation(owner, conversation_id) is None:
                return False
            if run_id is None:
                return True
            run = self._run(db, owner, run_id)
            return run is not None and run.conversation_id == conversation_id

    async def conversation_allowed(
        self, owner: UUID, conversation_id: UUID, run_id: UUID | None
    ) -> bool:
        return await asyncio.to_thread(self._conversation_allowed, owner, conversation_id, run_id)


def configured_explorer() -> SCV2Explorer:
    from app.scv2.import_corpus200 import NAMESPACE

    url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    secret = os.environ["AUTH_SESSION_SECRET"].encode()
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_timeout=1,
        connect_args={"connect_timeout": 2, "options": "-c statement_timeout=1500"},
    )
    driver = GraphDatabase.driver(
        os.environ["SCV2_NEO4J_URI"],
        auth=("neo4j", os.environ["SCV2_NEO4J_PASSWORD"]),
        connection_timeout=1,
        connection_acquisition_timeout=1,
        max_connection_pool_size=16,
    )
    graph = GraphStore(driver, "neo4j", NAMESPACE)  # type: ignore[no-untyped-call]
    storage = Storage(engine, graph, None)  # type: ignore[no-untyped-call]
    return SCV2Explorer(
        storage, sessionmaker(engine), hmac.digest(secret, b"explorer-evidence-v1", "sha256")
    )
