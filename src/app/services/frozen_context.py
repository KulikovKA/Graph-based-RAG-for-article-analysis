"""Связь закрытого FROZEN-профиля с DTO и снимками backend."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.evidence import CandidateEvidence
from app.frozen.packing import WordPiece, context
from app.frozen.search import FrozenSearch
from app.scv2.kernel import digest
from app.scv2.schema import chunk as scv2_chunk
from app.services.evidence_pack import EvidencePack, EvidencePackItem
from app.services.memory_cache import ScopedStageCache
from app.storage.models import DocumentRevision, EvidenceChunk, IndexMember, SourceDocument


@dataclass(frozen=True)
class FrozenContext:
    text: str
    pack: EvidencePack
    snapshot: dict[str, Any]
    evidence: list[dict[str, Any]]
    cache_key: str | None

    def prompt(self, prefix: str, suffix: str, count: Callable[[str], int], limit: int) -> str:
        rendered = prefix + self.text + suffix
        if limit < 1 or count(rendered) > limit:
            raise ValueError("Полный prompt превышает бюджет LLM")
        return rendered


def cache_identity(
    cache: ScopedStageCache,
    owner_id: UUID,
    conversation_id: UUID,
    question: str,
    language: str,
    result: dict[str, Any],
    allow_hybrid: bool,
) -> str:
    mt = result["translation"]
    return cache.key(
        "retrieval",
        owner_id,
        conversation_id,
        version=["frozen-012-v1", result["generation"]],
        models=[
            sha256(Path("config/scv2_models.lock.json").read_bytes()).hexdigest(),
            "e5-b1",
            "e3-0.15",
            "C2",
            mt["profile"],
            mt.get("binary_sha256"),
        ],
        params=[
            result["requested"],
            result["profile"],
            result["status"],
            result["graph_failure"],
            allow_hybrid,
            20,
            8192,
        ],
        inputs=[language, question, mt["text"]],
    )


def text_hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def pieces(
    row: dict[str, Any], text: str, chunks: Sequence[EvidenceChunk]
) -> list[tuple[EvidenceChunk, int, int]]:
    start, end = row["start"], row["end"]
    if not 0 <= start < end <= len(text) or row["text"] != text[start:end]:
        raise ValueError("Недопустимый срез окна")
    cursor = start
    parts = []
    for chunk in chunks:
        a, b = chunk.section_start, chunk.section_end
        if b <= cursor or a >= end:
            continue
        if (
            not 0 <= a < b <= len(text)
            or chunk.text != text[a:b]
            or text_hash(chunk.text) != chunk.hash
            or text[cursor:a].strip()
        ):
            raise ValueError("Нарушена привязка chunk")
        lo, hi = max(a, cursor), min(b, end)
        parts.append((chunk, lo - a, hi - a))
        cursor = hi
        if cursor == end:
            break
    if not parts or text[cursor:end].strip():
        raise ValueError("Нет chunk для окна")
    return parts


def provenance(result: dict[str, Any], row: dict[str, Any]) -> list[dict[str, Any]]:
    links = []
    for path in result["trace"].get("paths", [])[:50]:
        for edge in path["evidence"]["edges"]:
            for src in edge["source_relations"]:
                for w in src["windows"]:
                    if (
                        digest([w[k] for k in ("document_id", "text_sha256", "start", "end")])
                        == row["id"]
                    ):
                        links.append(
                            dict(
                                path_id=path["path_id"],
                                edge=edge["edge"]["key"],
                                triple=src["source_triple_id"],
                                window_id=w["window_id"],
                                start=w["start"],
                                end=w["end"],
                            )
                        )
    return links


def bind(
    session: Session,
    generation: UUID,
    result: dict[str, Any],
    packed: dict[str, Any],
    key: str | None,
) -> FrozenContext:
    from app.services.analysis_run import AnalysisRunService
    from app.services.retrieval import CandidateRetrievalService

    windows = packed["windows"]
    revisions = [UUID(result["mapping"][w["document_id"]]["revision_id"]) for w in windows]
    stmt = (
        select(DocumentRevision, SourceDocument, EvidenceChunk, scv2_chunk.c.source_document_id)
        .select_from(DocumentRevision)
        .join(IndexMember, IndexMember.revision_id == DocumentRevision.id)
        .join(SourceDocument, SourceDocument.id == DocumentRevision.document_id)
        .join(EvidenceChunk, EvidenceChunk.revision_id == DocumentRevision.id)
        .join(scv2_chunk, scv2_chunk.c.chunk_id == EvidenceChunk.id)
        .where(
            IndexMember.generation_id == generation,
            IndexMember.document_id == SourceDocument.id,
            DocumentRevision.id.in_(revisions),
            EvidenceChunk.section == "abstract",
        )
        .order_by(EvidenceChunk.section_start, EvidenceChunk.ordinal)
    )
    sources: dict[str, tuple[DocumentRevision, SourceDocument, list[EvidenceChunk]]] = {}
    for revision, doc, chunk, did in session.execute(stmt):
        sources.setdefault(did, (revision, doc, []))[2].append(chunk)
    items: list[EvidencePackItem] = []
    candidates: list[CandidateEvidence] = []
    refs = []
    for row in windows:
        did = row["document_id"]
        mapping = result["mapping"][did]
        if did not in sources:
            raise ValueError("Нет документа в generation")
        rev, doc, chunks = sources[did]
        payload = rev.normalized_json
        (section,) = payload["sections"]
        text = section["text"]
        sha = text_hash(text)
        if (
            digest(payload) != rev.content_hash
            or section["name"] != "abstract"
            or mapping["document_id"] != str(doc.id)
            or mapping["revision_id"] != str(rev.id)
            or mapping["source_revision"] != "sha256:" + sha
            or mapping["text_sha256"] != sha
            or row["text_sha256"] != sha
            or doc.external_id != did
            or doc.source != "openalex"
            or payload["external_id"] != did
            or doc.canonical_url != payload["canonical_url"]
            or any(c.revision_id != rev.id for c in chunks)
        ):
            raise ValueError("Нарушена привязка ревизии")
        ids = []
        channels = tuple(
            name
            for name, rows in result["channels"].items()
            if any(r["document_id"] == did for r in rows)
        )
        for chunk, start, end in pieces(row, text, chunks):
            candidate = CandidateRetrievalService._candidate(
                chunk, rev, doc, channels, row["score"]
            )
            candidates.append(candidate)
            item = EvidencePackItem(
                uuid4(),
                doc.id,
                rev.id,
                chunk.id,
                doc.source,
                doc.external_id,
                doc.canonical_url,
                doc.title,
                chunk.section,
                chunk.language,
                start,
                end,
                chunk.text[start:end],
                row["score"],
                row["score"],
            )
            items.append(item)
            ids.append(str(item.evidence_id))
        refs.append(
            dict(
                **mapping,
                source_id=did,
                window_id=row["id"],
                start=row["start"],
                end=row["end"],
                evidence_ids=ids,
                channels=list(channels),
                graph=provenance(result, row),
            )
        )
    pack = EvidencePack(tuple(items), packed["tokens"], 8192)
    snapshot, rows = AnalysisRunService._snapshot(pack, candidates, generation, len(result["rrf"]))
    snapshot["frozen"] = dict(
        requested=result["requested"],
        profile=result["profile"],
        translation=result["translation"]["profile"],
        status=result["status"],
        graph_failure=result["graph_failure"],
        windows=refs,
        references=packed["references"],
        context_sha256=packed["context_sha256"],
        text_sha256=text_hash(packed["text"]),
        tokens=packed["tokens"],
        budget=8192,
    )
    return FrozenContext(packed["text"], pack, snapshot, rows, key)


def retrieve(
    engine: FrozenSearch,
    question: str,
    language: str,
    profile: str,
    generation_id: UUID,
    owner_id: UUID,
    conversation_id: UUID,
    allow_hybrid: bool,
    cache: ScopedStageCache | None,
) -> FrozenContext:
    from app.frozen.index import GENERATION

    if str(generation_id) != GENERATION:
        raise ValueError("Ожидалась другая generation")
    with engine.operation(question, language, profile, allow_hybrid=allow_hybrid) as (
        session,
        result,
    ):
        if result["generation"] != str(generation_id):
            raise ValueError("Ожидалась другая generation")
        key = (
            cache_identity(
                cache, owner_id, conversation_id, question, language, result, allow_hybrid
            )
            if cache
            else None
        )
        return bind(
            session, generation_id, result, context(result, WordPiece(engine.cpu.tokenizer)), key
        )
