"""Durable SCV2 state в существующей PostgreSQL."""

import json
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from tqdm import tqdm

from app.domain.external_ids import canonical_external_id
from app.storage.models import (
    DocumentRevision,
    EvidenceChunk,
    IndexGeneration,
    IndexMember,
    RevisionIndexAck,
    SourceDocument,
)

from . import schema
from .graph import batches, concept_records
from .kernel import DIMENSION, canonical, digest
from .state import entity_row, pack_vectors, read_entity, restore, unpack_vectors

LOCK = 736210936194051
WRITER_LOCK = LOCK + 1


def stable_id(kind, value):
    return uuid5(NAMESPACE_URL, "main:scv2:v1:" + kind + ":" + str(value))


def text_hash(value):
    return sha256(value.encode("utf-8")).hexdigest()


def all_rows(session, table):
    return session.execute(select(table).execution_options(yield_per=100)).mappings()


def singleton(session):
    return session.execute(select(schema.generation)).mappings().one_or_none()


@contextmanager
def locked(engine, *, reader=False):
    # Session-level locks переживают commit; соединение нельзя вернуть в pool с lock.
    # Writer объявляет intent отдельным durable marker до изменения внешних БД.
    with engine.connect() as connection:
        mode = "_shared" if reader else ""
        if not reader:
            acquired = connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": WRITER_LOCK}
            )
            connection.commit()
            if not acquired:
                raise RuntimeError("SCV2 writer already active")
        try:
            connection.execute(text(f"SELECT pg_advisory_lock{mode}(:key)"), {"key": LOCK})
            connection.commit()
            try:
                with Session(bind=connection) as session:
                    if reader:
                        state = singleton(session)
                        if (
                            state is None
                            or state["pending_id"] is not None
                            or state["current_id"] is None
                        ):
                            raise RuntimeError("SCV2 generation unavailable")
                    yield session
            finally:
                connection.rollback()
                connection.execute(text(f"SELECT pg_advisory_unlock{mode}(:key)"), {"key": LOCK})
                connection.commit()
        finally:
            if not reader:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": WRITER_LOCK})
                connection.commit()


def normalized(doc, recipe_hash):
    key = canonical_external_id("openalex", doc["document_id"])
    if (
        key != doc["document_id"]
        or text_hash(doc["text"]) != doc["text_sha256"]
        or doc["revision_id"] != "sha256:" + doc["text_sha256"]
    ):
        raise ValueError("Invalid source document identity")
    return dict(
        source="openalex",
        external_id=key,
        canonical_url=doc["source_url"],
        kind="article",
        title=doc["title"],
        publication_date=None,
        source_updated_at=None,
        sections=[dict(name="abstract", text=doc["text"], language=doc["language"])],
        metadata={key: value for key, value in doc.items() if key != "text"}
        | {"scv2_dense_recipe": recipe_hash},
    )


def validate_chunk(chunk, doc):
    if (
        chunk["document_id"] != doc["document_id"]
        or chunk["text_sha256"] != doc["text_sha256"]
        or not 0 <= chunk["start"] < chunk["end"] <= len(doc["text"])
        or doc["text"][chunk["start"] : chunk["end"]] != chunk["text"]
    ):
        raise ValueError("Invalid source chunk span")


def put_documents(session, documents, chunks, dense_recipe, update_id):
    docs = {doc["document_id"]: doc for doc in documents}
    if len(docs) != len(documents):
        raise ValueError("Duplicate document")
    if len({c["id"] for c, _ in chunks}) != len(chunks):
        raise ValueError("Duplicate chunk")
    mapping = {r["source_id"]: dict(r) for r in all_rows(session, schema.document)}
    new = set(docs) - mapping.keys()
    for doc in documents:
        did = doc["document_id"]
        payload = normalized(doc, dense_recipe)
        if did in mapping:
            revision = session.get(DocumentRevision, mapping[did]["revision_id"])
            if revision.normalized_json != payload:
                raise ValueError("Existing document changed; append only")
            continue
        source = session.scalar(
            select(SourceDocument).where(
                SourceDocument.source == "openalex", SourceDocument.external_id == did
            )
        )
        if source is None:
            source = SourceDocument(
                id=stable_id("document", did),
                source="openalex",
                external_id=did,
                canonical_url=doc["source_url"],
                kind="article",
                title=doc["title"],
            )
            session.add(source)
            session.flush()
        content = digest(payload)
        revision = session.scalar(
            select(DocumentRevision).where(
                DocumentRevision.document_id == source.id, DocumentRevision.content_hash == content
            )
        )
        if revision is None:
            revision = DocumentRevision(
                id=stable_id("revision", [str(source.id), content]),
                document_id=source.id,
                content_hash=content,
                normalized_json=payload,
                ingest_state="normalized",
            )
            session.add(revision)
            session.flush()
        elif revision.normalized_json != payload:
            raise ValueError("Revision content conflict")
        row = dict(
            source_id=did,
            document_id=source.id,
            revision_id=revision.id,
            source_revision=doc["revision_id"],
            text_hash=doc["text_sha256"],
        )
        session.execute(insert(schema.document).values(**row))
        mapping[did] = row
    existing = {r["source_id"]: dict(r) for r in all_rows(session, schema.chunk)}
    compatible_chunks = {}
    if new:
        for chunk in session.scalars(
            select(EvidenceChunk).where(
                EvidenceChunk.revision_id.in_([mapping[did]["revision_id"] for did in new])
            )
        ):
            key = (chunk.revision_id, chunk.section, chunk.ordinal)
            if key in compatible_chunks:
                raise ValueError("Existing revision has ambiguous chunks")
            compatible_chunks[key] = chunk
    position = len(existing)
    ordinals = Counter()
    chunk_rows, vector_rows = [], []
    for c, vector in chunks:
        did = c["document_id"]
        validate_chunk(c, docs[did])
        raw = pack_vectors(vector, (DIMENSION,))
        ordinal = ordinals[did]
        ordinals[did] += 1
        revision_id = mapping[did]["revision_id"]
        row = dict(
            id=stable_id("chunk", [str(revision_id), c["id"]]),
            revision_id=revision_id,
            section="abstract",
            ordinal=ordinal,
            text=c["text"],
            section_start=c["start"],
            section_end=c["end"],
            hash=text_hash(c["text"]),
            language=docs[did]["language"],
        )
        if c["id"] in existing:
            saved = existing[c["id"]]
            chunk = session.get(EvidenceChunk, saved["chunk_id"])
            if (
                saved["vector"] != raw
                or saved["recipe_hash"] != dense_recipe
                or saved["source_document_id"] != did
                or any(getattr(chunk, k) != v for k, v in row.items() if k != "id")
            ):
                raise ValueError("Existing chunk changed")
            continue
        if did not in new:
            raise ValueError("Cannot append chunks to existing revision")
        compatible = compatible_chunks.pop((revision_id, "abstract", ordinal), None)
        if compatible is None:
            chunk_rows.append(row)
        else:
            if any(getattr(compatible, k) != v for k, v in row.items() if k != "id"):
                raise ValueError("Existing revision has incompatible chunks")
            row["id"] = compatible.id
        vector_rows.append(
            dict(
                source_id=c["id"],
                chunk_id=row["id"],
                source_document_id=did,
                position=position,
                recipe_hash=dense_recipe,
                vector=raw,
                introduced_generation=update_id,
            )
        )
        position += 1
    if not new <= ordinals.keys() or compatible_chunks:
        raise ValueError("New document lacks chunks or existing revision has extra chunks")
    for group in batches(chunk_rows):
        session.execute(insert(EvidenceChunk), group)
    for group in batches(vector_rows):
        session.execute(insert(schema.chunk), group)
    return mapping, new


def check_profile(entity, doc):
    for evidence in entity.profile["evidence"]:
        if evidence["revision_id"] != doc["revision_id"]:
            raise ValueError("Entity revision mismatch")
        for start, end, value in (
            ("start", "end", "text"),
            ("mention_start", "mention_end", "mention_text"),
        ):
            if start in evidence and not (
                0 <= evidence[start] < evidence[end] <= len(doc["text"])
                and doc["text"][evidence[start] : evidence[end]] == evidence[value]
            ):
                raise ValueError("Entity evidence span mismatch")
    for window in json.loads(entity.windows_json):
        for ref in window["provenance"]:
            if (
                ref["document_id"] != doc["document_id"]
                or ref["revision_id"] != doc["revision_id"]
                or ref["text_sha256"] != doc["text_sha256"]
                or not 0 <= ref["input_start"] < ref["input_end"] <= len(doc["text"])
                or doc["text"][ref["input_start"] : ref["input_end"]] != window["text"]
            ):
                raise ValueError("Entity S1 window mismatch")


def save_entities(session, entities, mapping, update_id):
    for group in tqdm(batches(entities), desc="Entity state PG", unit="batch"):
        session.execute(
            insert(schema.entity),
            [
                entity_row(e, mapping[e.document_id]["revision_id"])
                | {"introduced_generation": update_id}
                for e in group
            ],
        )


def save_state(session, state, previous=None):
    before = previous or {"versions": {}, "edges": [], "queue": [], "nesting_rejected": []}
    pairs = set(map(tuple, state["edges"])) - set(map(tuple, before["edges"]))
    if set(map(tuple, before["edges"])) - set(map(tuple, state["edges"])):
        raise ValueError("EE adjacency is append only")
    for group in batches(sorted(pairs)):
        session.execute(insert(schema.ee), [dict(a=a, b=b) for a, b in group])
    changed = [
        dict(concept_id=k, version=v)
        for k, v in state["versions"].items()
        if before["versions"].get(k) != v
    ]
    for group in batches(changed):
        statement = pg_insert(schema.version).values(group)
        session.execute(
            statement.on_conflict_do_update(
                index_elements=["concept_id"], set_={"version": statement.excluded.version}
            )
        )
    for kind, field in (("queue", "queue"), ("nesting", "nesting_rejected")):
        old, new = before[field], state[field]
        if old == new:
            continue
        session.execute(delete(schema.candidate).where(schema.candidate.c.kind == kind))
        rows = [
            dict(
                kind=kind,
                position=i,
                entry=canonical(item if kind == "queue" else item[0]),
                dependencies=[] if kind == "queue" else item[1],
            )
            for i, item in enumerate(new)
        ]
        for group in batches(rows):
            session.execute(insert(schema.candidate), group)


def load_catalog(session, graph, identity):
    docs = {row["revision_id"]: row for row in all_rows(session, schema.document)}
    entities = []
    for row in all_rows(session, schema.entity):
        entity = read_entity(row)
        doc = docs[row["revision_id"]]
        if entity.document_id != doc["source_id"] or any(
            evidence["revision_id"] != doc["source_revision"]
            for evidence in entity.profile["evidence"]
        ):
            raise ValueError("Stored entity document/revision mapping mismatch")
        entities.append(entity)
    by_id = {entity.entity_id: entity for entity in entities}
    records = concept_records(
        graph.rows("nodes", concepts=True),
        graph.rows("edges", concepts=True),
        by_id,
        identity["config_hash"],
    )
    versions = {row["concept_id"]: row["version"] for row in all_rows(session, schema.version)}
    pairs = sorted((row["a"], row["b"]) for row in all_rows(session, schema.ee))
    pending = list(
        session.execute(
            select(schema.candidate).order_by(schema.candidate.c.kind, schema.candidate.c.position)
        ).mappings()
    )
    state = dict(
        concepts=records,
        versions=versions,
        edges=pairs,
        queue=[json.loads(r["entry"]) for r in pending if r["kind"] == "queue"],
        nesting_rejected=[
            (json.loads(r["entry"]), r["dependencies"]) for r in pending if r["kind"] == "nesting"
        ],
    )
    return restore(entities, identity, state)


def corpus_digest(documents, chunks, recipe):
    return digest(
        [
            sorted((doc["document_id"], digest(normalized(doc, recipe))) for doc in documents),
            [
                (
                    c["id"],
                    c["document_id"],
                    c["start"],
                    c["end"],
                    text_hash(c["text"]),
                    sha256(pack_vectors(vector, (DIMENSION,))).hexdigest(),
                )
                for c, vector in chunks
            ],
        ]
    )


def stored_corpus_digest(session, recipe):
    query = select(
        schema.document, DocumentRevision.normalized_json, DocumentRevision.content_hash
    ).join(DocumentRevision, DocumentRevision.id == schema.document.c.revision_id)
    docs = {}
    for row in session.execute(query).mappings():
        payload = row["normalized_json"]
        (section,) = payload["sections"]
        doc = {k: v for k, v in payload["metadata"].items() if k != "scv2_dense_recipe"}
        doc["text"] = section["text"]
        if (
            payload != normalized(doc, recipe)
            or digest(payload) != row["content_hash"]
            or doc["document_id"] != row["source_id"]
            or doc["revision_id"] != row["source_revision"]
            or doc["text_sha256"] != row["text_hash"]
        ):
            raise ValueError("Stored source revision mismatch")
        docs[row["source_id"]] = (doc, row["revision_id"])
    query = (
        select(
            schema.chunk,
            EvidenceChunk.revision_id,
            EvidenceChunk.text,
            EvidenceChunk.section_start,
            EvidenceChunk.section_end,
            EvidenceChunk.hash,
            EvidenceChunk.section,
            EvidenceChunk.ordinal,
            EvidenceChunk.language,
        )
        .join(EvidenceChunk, EvidenceChunk.id == schema.chunk.c.chunk_id)
        .order_by(schema.chunk.c.position)
    )
    chunks = []
    ordinals = Counter()
    for position, row in enumerate(session.execute(query).mappings()):
        did = row["source_document_id"]
        doc, revision_id = docs[did]
        chunk = dict(
            id=row["source_id"],
            document_id=did,
            start=row["section_start"],
            end=row["section_end"],
            text=row["text"],
            text_sha256=doc["text_sha256"],
        )
        validate_chunk(chunk, doc)
        if (
            row["position"] != position
            or row["revision_id"] != revision_id
            or row["ordinal"] != ordinals[did]
            or row["section"] != "abstract"
            or row["language"] != doc["language"]
            or row["hash"] != text_hash(row["text"])
            or row["recipe_hash"] != recipe
        ):
            raise ValueError("Stored chunk mapping mismatch")
        ordinals[did] += 1
        chunks.append((chunk, unpack_vectors(row["vector"], (DIMENSION,))))
    if ordinals.keys() != docs.keys():
        raise ValueError("Missing document chunks")
    return corpus_digest([doc for doc, _ in docs.values()], chunks, recipe)


def dense_rows(session):
    query = (
        select(
            schema.chunk,
            schema.document.c.document_id,
            schema.document.c.revision_id,
            EvidenceChunk.text,
            EvidenceChunk.section_start,
            EvidenceChunk.section_end,
            EvidenceChunk.hash,
        )
        .join(schema.document, schema.document.c.source_id == schema.chunk.c.source_document_id)
        .join(EvidenceChunk, EvidenceChunk.id == schema.chunk.c.chunk_id)
        .order_by(schema.chunk.c.position)
    )
    for row in session.execute(query.execution_options(yield_per=100)).mappings():
        yield dict(row) | {"vector": unpack_vectors(row["vector"], (DIMENSION,))}


def points(session, role, update_id=None):
    if role == "entities":
        table = schema.entity
        query = select(
            table,
            schema.document.c.source_id,
            schema.document.c.document_id,
            schema.document.c.source_revision,
        ).join(schema.document, schema.document.c.revision_id == table.c.revision_id)
    else:
        table = schema.chunk
        query = select(
            table,
            schema.document.c.document_id,
            schema.document.c.revision_id,
            schema.document.c.source_revision,
        ).join(schema.document, schema.document.c.source_id == table.c.source_document_id)
    if update_id is not None:
        query = query.where(table.c.introduced_generation == update_id)
    for row in session.execute(query.execution_options(yield_per=100)).mappings():
        source_id = row["entity_id"] if role == "entities" else row["source_id"]
        if role == "entities":
            vector = unpack_vectors(row["vectors"], (2, DIMENSION)).astype("<f4")
            vector = dict(name=vector[0].tolist(), context=vector[1].tolist())
            doc = row["source_id"]
            pid = stable_id("entity", source_id)
        else:
            vector = unpack_vectors(row["vector"], (DIMENSION,)).astype("<f4").tolist()
            doc = row["source_document_id"]
            pid = row["chunk_id"]
        yield dict(
            id=str(pid),
            vector=vector,
            payload=dict(
                source_id=source_id,
                source_document_id=doc,
                document_id=str(row["document_id"]),
                revision_id=str(row["revision_id"]),
                source_revision=row["source_revision"],
                recipe_hash=row["recipe_hash"],
                generation=str(row["introduced_generation"]),
                **({"entity_id": source_id} if role == "entities" else {"chunk_id": str(pid)}),
            ),
        )


def publish(session, update_id, manifest):
    state = singleton(session)
    if state["pending_id"] != update_id:
        raise ValueError("Publication ledger mismatch")
    configs = {
        backend: dict(indexer_version="scv2-storage-v1", projection_version=str(update_id))
        for backend in ("domain_graph", "qdrant")
    }
    session.add(
        IndexGeneration(
            id=update_id,
            parent_id=state["current_id"],
            config_versions_json=configs | {"scv2": manifest},
        )
    )
    session.flush()
    mappings = list(all_rows(session, schema.document))
    for group in batches(mappings):
        session.execute(
            insert(IndexMember),
            [
                dict(
                    generation_id=update_id,
                    document_id=r["document_id"],
                    revision_id=r["revision_id"],
                )
                for r in group
            ],
        )
        session.execute(
            insert(RevisionIndexAck),
            [
                dict(revision_id=r["revision_id"], backend=backend, **config)
                for r in group
                for backend, config in configs.items()
            ],
        )
    # Публичный IndexCatalog не трогаем до отдельной приёмки retrieval.
    session.execute(update(schema.generation).values(current_id=update_id, pending_id=None))
    session.execute(
        update(schema.ledger).where(schema.ledger.c.id == update_id).values(status="verified")
    )
    session.execute(delete(schema.patch).where(schema.patch.c.update_id == update_id))
    session.commit()


def state_bytes(session):
    return {
        table.name: session.scalar(
            text("SELECT pg_total_relation_size(CAST(:name AS regclass))"), {"name": table.name}
        )
        for table in schema.TABLES
    }


def verify_publication(session, generation_id, manifest):
    expected = {
        (row["document_id"], row["revision_id"]) for row in all_rows(session, schema.document)
    }
    members = {
        (row.document_id, row.revision_id)
        for row in session.scalars(
            select(IndexMember).where(IndexMember.generation_id == generation_id)
        )
    }
    generation = session.get(IndexGeneration, generation_id)
    if (
        generation is None
        or members != expected
        or generation.config_versions_json["scv2"] != manifest
    ):
        raise ValueError("Staged generation membership or manifest mismatch")
    acknowledgements = {
        (ack.revision_id, ack.backend)
        for ack in session.scalars(
            select(RevisionIndexAck).where(
                RevisionIndexAck.indexer_version == "scv2-storage-v1",
                RevisionIndexAck.projection_version == str(generation_id),
            )
        )
    }
    required = {
        (revision, backend) for _, revision in expected for backend in ("qdrant", "domain_graph")
    }
    if acknowledgements != required:
        raise ValueError("Incomplete staged ACK")
