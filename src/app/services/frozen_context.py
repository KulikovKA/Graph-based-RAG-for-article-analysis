"""Связь закрытого FROZEN-профиля с DTO и снимками backend."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.contracts import ChannelCoverageV1, CoverageV1, SourceCoverageV1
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

    def coverage(self) -> CoverageV1:
        frozen = self.snapshot["frozen"]
        channels = [
            ChannelCoverageV1(channel=name, status=status)
            for name, status in frozen["channels"].items()
        ]
        degraded = frozen["status"] == "degraded"
        if degraded:
            channels.append(ChannelCoverageV1(
                channel="graph", status="unavailable", reason_code="FROZEN_GRAPH_UNAVAILABLE",
            ))
        return CoverageV1(
            sources=[
                SourceCoverageV1(source="openalex", status="ok" if self.pack.items else "empty")
            ],
            channels=channels, partial=degraded, historical=False,
        )

    def prompt(self, prefix: str, suffix: str, count: Callable[[str], int], limit: int) -> str:
        rendered = prefix + self.text + suffix
        if limit < 1 or count(rendered) > limit:
            raise ValueError("Полный prompt превышает бюджет LLM")
        return rendered


@dataclass(frozen=True)
class FrozenCacheAccess:
    idea_version: str
    runtime_identity: dict[str, Any]
    authorize: Callable[[], None]
    write_guard: Callable[[], AbstractContextManager[None]]


def cache_dimensions(
    question: str, language: str, result: dict[str, Any], allow_hybrid: bool,
    access: FrozenCacheAccess | None = None,
) -> dict[str, Any]:
    mt = result["translation"]
    return dict(
        version=["frozen-012-v2", result["generation"], access.idea_version if access else ""],
        models=[
            sha256(Path("config/scv2_models.lock.json").read_bytes()).hexdigest(),
            "e5-b1", "e3-0.15", "C2", mt["profile"], mt.get("binary_sha256"),
            access.runtime_identity if access else {},
        ],
        params=[
            result["requested"], result["profile"], result["status"],
            result["graph_failure"], allow_hybrid, 20, 8192,
        ],
        inputs=[language, question, mt["text"]],
    )


def cache_identity(
    cache: ScopedStageCache,
    owner_id: UUID,
    conversation_id: UUID,
    question: str,
    language: str,
    result: dict[str, Any],
    allow_hybrid: bool,
) -> str:
    return cache.key(
        "retrieval",
        owner_id,
        conversation_id,
        **cache_dimensions(question, language, result, allow_hybrid),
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
                        digest([w[k] for k in ("document_id", "text_sha256", "start", "end")])  # type: ignore[no-untyped-call]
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


def cache_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Ссылки на публичные окна и provenance, без текста запроса и корпуса."""
    rows = result["rrf"][:20]
    return {
        **{name: result[name] for name in (
            "generation", "requested", "profile", "status", "graph_failure",
        )},
        "translation": {"profile": result["translation"]["profile"]},
        "candidate_count": len(result["rrf"]),
        "mapping": {row["document_id"]: result["mapping"][row["document_id"]] for row in rows},
        "channels": {
            name: [{"document_id": row["document_id"]} for row in rows]
            for name, rows in result["channels"].items()
        },
        "rrf": [
            {name: row[name] for name in (
                "document_id", "id", "start", "end", "text_sha256", "score",
            )}
            for row in rows
        ],
        "window_provenance": {
            row["id"]: provenance(result, row) for row in rows
        },
    }


def restore_candidates(
    session: Session, generation: UUID, payload: dict[str, Any],
) -> dict[str, Any]:
    """Перечитать окна из ревизий текущего поколения перед точной упаковкой."""
    rows = payload["rrf"]
    count = payload["candidate_count"]
    if type(count) is not int or not 0 <= count <= 400 or len(rows) != min(count, 20):
        raise ValueError("Неверное число кандидатов FROZEN cache")
    restored = []
    for row in rows:
        mapping = payload["mapping"][row["document_id"]]
        doc_id, rev_id = UUID(mapping["document_id"]), UUID(mapping["revision_id"])
        member = session.get(IndexMember, (generation, doc_id))
        revision = session.get(DocumentRevision, rev_id)
        if (
            member is None or member.revision_id != rev_id or revision is None
            or revision.document_id != doc_id
            or digest(revision.normalized_json) != revision.content_hash  # type: ignore[no-untyped-call]
        ):
            raise ValueError("Нарушена привязка FROZEN cache к generation")
        (section,) = revision.normalized_json["sections"]
        text = section["text"]
        start, end = row["start"], row["end"]
        if (
            section["name"] != "abstract"
            or text_hash(text) != row["text_sha256"]
            or not 0 <= start < end <= len(text)
        ):
            raise ValueError("Неверное окно FROZEN cache")
        restored.append({**row, "text": text[start:end]})
    return {**payload, "rrf": restored}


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
            digest(payload) != rev.content_hash  # type: ignore[no-untyped-call]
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
                graph=(
                    result["window_provenance"][row["id"]]
                    if "window_provenance" in result else provenance(result, row)
                ),
            )
        )
    pack = EvidencePack(tuple(items), packed["tokens"], 8192)
    snapshot, rows = AnalysisRunService._snapshot(
        pack, candidates, generation, result.get("candidate_count", len(result["rrf"])),
    )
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
        text=packed["text"],
        channels={name: "ok" if rows else "empty" for name, rows in result["channels"].items()},
    )
    return FrozenContext(packed["text"], pack, snapshot, rows, key)


def restore_text(
    session: Session, generation: UUID | None, snapshot: dict[str, Any], pack: EvidencePack,
) -> str:
    """Восстановить полный контекст из неизменяемых ревизий, включая пробелы между chunks."""
    frozen = snapshot["frozen"]
    if (
        generation is None or snapshot["generation_id"] != str(generation)
        or len(frozen["windows"]) > 20
    ):
        raise ValueError("Нарушена область FROZEN snapshot")
    items = {str(item.evidence_id): item for item in pack.items}
    used = []
    fragments = []
    refs = []
    seen = set()
    for window in frozen["windows"]:
        doc_id, rev_id = UUID(window["document_id"]), UUID(window["revision_id"])
        revision = session.get(DocumentRevision, rev_id)
        document = session.get(SourceDocument, doc_id)
        member = session.get(IndexMember, (generation, doc_id))
        if (
            revision is None or document is None or member is None
            or revision.document_id != doc_id or member.revision_id != rev_id
            or doc_id in seen or document.external_id != window["source_id"]
            or digest(revision.normalized_json) != revision.content_hash  # type: ignore[no-untyped-call]
        ):
            raise ValueError("Нарушена привязка ревизии")
        seen.add(doc_id)
        (section,) = revision.normalized_json["sections"]
        text = section["text"]
        sha = text_hash(text)
        start, end = window["start"], window["end"]
        if (
            section["name"] != "abstract"
            or not 0 <= start < end <= len(text)
            or sha != window["text_sha256"]
            or window["source_revision"] != "sha256:" + sha
            or revision.normalized_json["external_id"] != document.external_id
            or revision.normalized_json["canonical_url"] != document.canonical_url
        ):
            raise ValueError("Нарушена привязка окна")
        selected = [items[evidence_id] for evidence_id in window["evidence_ids"]]
        chunks = []
        for item in selected:
            chunk = session.get(EvidenceChunk, item.chunk_id)
            if (
                chunk is None or item.document_id != doc_id or item.revision_id != rev_id
                or chunk.revision_id != rev_id or chunk.section != "abstract"
                or item.external_id != document.external_id
                or item.canonical_url != document.canonical_url
            ):
                raise ValueError("Нарушена привязка evidence")
            chunks.append(chunk)
        parts = pieces({"start": start, "end": end, "text": text[start:end]}, text, chunks)
        if len(parts) != len(selected) or any(
            (chunk.id, lo, hi, chunk.text[lo:hi])
            != (item.chunk_id, item.span_start, item.span_end, item.quoted_span)
            for (chunk, lo, hi), item in zip(parts, selected, strict=True)
        ):
            raise ValueError("Нарушены offsets evidence")
        used.extend(window["evidence_ids"])
        fragments.append(f"[{document.external_id}] {text[start:end]}")
        refs.append(dict(document_id=document.external_id, text_sha256=sha, start=start, end=end))
    full = "\n\n".join(fragments)
    if (
        used != list(items) or full != frozen.get("text", full)
        or text_hash(full) != frozen["text_sha256"]
        or refs != frozen["references"]
        or digest(refs) != frozen["context_sha256"]  # type: ignore[no-untyped-call]
    ):
        raise ValueError("Нарушен digest FROZEN context")
    return full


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
    access: FrozenCacheAccess | None = None,
) -> FrozenContext:
    if cache is not None and access is not None:
        access.authorize()
        with engine.reader(profile, generation_id) as (generation, session):
            mt = engine.translation(question, language)
            identity = dict(
                generation=str(generation), requested=profile, profile=profile,
                status="ok", graph_failure=None, translation=mt,
            )
            dimensions = cache_dimensions(question, language, identity, allow_hybrid, access)
            cache_key = cache.key("retrieval", owner_id, conversation_id, **dimensions)
            tokenizer = WordPiece(engine.cpu.tokenizer)
            bound: FrozenContext | None = None

            def validate(payload: dict[str, Any]) -> dict[str, Any]:
                nonlocal bound
                if (
                    not isinstance(payload, dict)
                    or any(payload[name] != identity[name] for name in (
                        "generation", "requested", "profile", "status", "graph_failure",
                    ))
                    or payload["translation"] != {"profile": mt["profile"]}
                ):
                    raise ValueError("Неверная область FROZEN cache")
                names = ("graph" if profile == "hybrid_graph" else "bm25", "dense")
                if set(payload["channels"]) != set(names):
                    raise ValueError("Неверные каналы FROZEN cache")
                payload["channels"] = {name: payload["channels"][name] for name in names}
                restored = restore_candidates(session, generation, payload)
                bound = bind(session, generation, restored, context(restored, tokenizer), cache_key)
                return payload

            def compute() -> dict[str, Any]:
                nonlocal bound
                access.authorize()
                result = engine.rank(session, generation, mt, profile, allow_hybrid=allow_hybrid)
                bound = bind(session, generation, result, context(result, tokenizer), cache_key)
                return cache_payload(result)

            cache.get_or_compute(
                "retrieval", owner_id, conversation_id, **dimensions,
                authorize=access.authorize, validate=validate, compute=compute,
                should_cache=lambda payload: payload["status"] == "ok",
                write_guard=access.write_guard,
            )
            assert bound is not None
            return bound

    with engine.operation(
        question, language, profile, allow_hybrid=allow_hybrid, expected_generation=generation_id
    ) as (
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
