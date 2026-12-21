"""Живой тест на отдельном disposable PG/Neo4j/Qdrant (только синтетические данные)."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep

import numpy as np
import pytest
from neo4j import GraphDatabase
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.graph import GraphStore, concept_rows, properties
from app.scv2.kernel import Catalog, Config, Entity
from app.scv2.state import math_digest
from app.scv2.storage import Storage
from app.scv2.vectors import VectorStore
from app.storage.models import (
    DocumentRevision,
    EvidenceChunk,
    IndexCatalog,
    IndexGeneration,
    IndexMember,
    RevisionIndexAck,
    SourceDocument,
)

RECIPE = "a" * 64
DENSE = "b" * 64
CONFIG = Config.from_dict(
    dict(ec=dict(name=0.91, context=0.87), cc=dict(name=0.93, context=0.90), delta="1/20")
)


def prepared(number, axis=0):
    did, eid = f"W{number}", f"entity-{number}"
    text = "identical synthetic text"
    h = db.text_hash(text)
    doc = dict(
        document_id=did,
        text=text,
        revision_id="sha256:" + h,
        text_sha256=h,
        title="Synthetic",
        language="en",
        source_url="https://example.test/" + did,
    )
    vector = np.zeros(384)
    vector[axis] = 1.0
    vector[1] = -0.0
    e = Entity.create(
        dict(
            entity_id=eid,
            document_id=did,
            name="identical",
            entity_types=["METHOD"],
            expansions={},
            evidence=[
                dict(
                    document_id=did,
                    revision_id=doc["revision_id"],
                    start=0,
                    end=len(text),
                    text=text,
                    mention_start=0,
                    mention_end=9,
                    mention_text=text[:9],
                )
            ],
        ),
        [
            dict(
                text=text,
                provenance=[
                    dict(
                        document_id=did,
                        revision_id=doc["revision_id"],
                        input_start=0,
                        input_end=len(text),
                        text_sha256=h,
                    )
                ],
            )
        ],
        [vector, vector * 0.5],
        RECIPE,
    )
    c = dict(id="chunk-" + did, document_id=did, start=0, end=len(text), text=text, text_sha256=h)
    return doc, (c, vector), e


def graph_rows(doc, entity, identity):
    ns = identity["graph_namespace"] + ":"
    did, eid = doc["document_id"], entity.entity_id
    nodes = [
        dict(label="RELEXDocument", properties=properties(doc, ns + did, identity)),
        dict(
            label="RELEXEntity",
            properties=properties(
                dict(
                    entity_id=eid,
                    document_id=did,
                    name=entity.name,
                    revision_id=doc["revision_id"],
                    source_offsets=[
                        dict(entity_id=eid, start=0, end=9, surface_text=doc["text"][:9])
                    ],
                ),
                ns + eid,
                identity,
            ),
        ),
    ]
    edges = [
        dict(
            type="RELEX_MENTIONS",
            head=ns + did,
            tail=ns + eid,
            properties=properties(
                dict(document_id=did, revision_id=doc["revision_id"]),
                ns + "mention:" + eid,
                identity,
            ),
        )
    ]
    return nodes, edges


class Fixture:
    def __init__(self):
        rows = [prepared(1), prepared(2)] + [prepared(i, axis=2) for i in (10, 11, 12)]
        self.docs, self.chunks, entities = map(list, zip(*rows, strict=True))
        self.catalog = Catalog(entities, CONFIG, "synthetic", RECIPE)
        self.catalog.add_edges(
            [
                ("entity-1", "entity-2"),
                ("entity-10", "entity-11"),
                ("entity-10", "entity-12"),
                ("entity-11", "entity-12"),
            ]
        )
        self.catalog.initialize({"entity-1", "entity-2"})
        for cid, members in (
            ("retired", ("entity-10", "entity-11")),
            ("inner-a", ("entity-10", "entity-11")),
            ("inner-b", ("entity-11", "entity-12")),
            ("outer", ("entity-10", "entity-11", "entity-12")),
        ):
            trial = self.catalog.stabilize(members)
            self.catalog.put(self.catalog.concept(cid, 1, trial, members, []))
            if cid == "retired":
                self.catalog.remove(cid)
        self.catalog.prepare_cc()
        while self.catalog.merge_next():
            pass
        assert self.catalog.nesting_rejected
        assert "retired" in self.catalog.versions
        self.identity = dict(
            config=CONFIG.to_dict(),
            config_hash=self.catalog.config_hash,
            namespace="synthetic",
            recipe_hash=RECIPE,
            threads=1,
            graph_namespace="synthetic",
            graph_fingerprint="fixture",
            dense_recipe=DENSE,
            source_hashes={"fake": "test"},
            source_generation="synthetic-generation",
        )
        self.nodes, self.edges = [], []
        for doc, entity in zip(self.docs, entities, strict=True):
            nodes, edges = graph_rows(doc, entity, self.identity)
            self.nodes.extend(nodes)
            self.edges.extend(edges)
        for concept in self.catalog.concepts.values():
            node, edges = concept_rows(concept, self.catalog, self.identity, "initial")
            self.nodes.append(node)
            self.edges.extend(edges.values())

    def load(self):
        # Ожидаемые значения из независимого Python readback fixture.
        from collections import Counter
        from hashlib import sha256

        from app.scv2.graph import dumps

        h, counts = sha256(), Counter()
        for kind in ("nodes", "edges"):
            for row in self.graph_rows(kind):
                h.update((dumps(row) + "\n").encode())
                counts[row.get("label", row.get("type"))] += 1
        return (
            self.docs,
            self.chunks,
            self.catalog,
            self.identity,
            dict(
                graph_digest=h.hexdigest(),
                counts=dict(counts),
                math_digest=math_digest(self.catalog),
                corpus_digest=db.corpus_digest(self.docs, self.chunks, DENSE),
            ),
        )

    def graph_rows(self, kind):
        yield from sorted(getattr(self, kind), key=lambda row: row["properties"]["key"])


@pytest.mark.skipif(not os.environ.get("SCV2_TEST_DATABASE_URL"), reason="isolated DBs required")
def test_real_storage_failure_resume_and_reader_drain(monkeypatch):
    engine = create_engine(os.environ["SCV2_TEST_DATABASE_URL"])
    driver = GraphDatabase.driver(
        os.environ["SCV2_TEST_NEO4J_URI"], auth=("neo4j", os.environ["SCV2_TEST_NEO4J_PASSWORD"])
    )
    driver.verify_connectivity()
    graph = GraphStore(driver, "neo4j", "synthetic")
    vectors = VectorStore(os.environ["SCV2_TEST_QDRANT_URL"])
    storage = Storage(engine, graph, vectors)
    source = Fixture()
    with Session(engine) as session:
        assert db.singleton(session) is None, "Use a fresh disposable database"
        legacy = SourceDocument(
            source="openalex",
            external_id="W1",
            canonical_url="https://legacy.test",
            kind="article",
            title="Legacy",
        )
        session.add(legacy)
        session.flush()
        revision = DocumentRevision(
            document_id=legacy.id,
            content_hash="c" * 64,
            normalized_json={"original": "legacy"},
            ingest_state="indexed",
        )
        session.add(revision)
        session.flush()
        legacy.active_revision_id = revision.id
        old_chunk = EvidenceChunk(
            revision_id=revision.id,
            section="abstract",
            ordinal=0,
            text="legacy",
            section_start=0,
            section_end=6,
            hash=db.text_hash("legacy"),
            language="en",
        )
        old_generation = IndexGeneration(config_versions_json={"legacy": "v1"})
        session.add_all([old_chunk, old_generation])
        session.flush()
        legacy_id, legacy_revision_id, legacy_generation_id, legacy_chunk_id = (
            legacy.id,
            revision.id,
            old_generation.id,
            old_chunk.id,
        )
        session.add(
            IndexMember(
                generation_id=legacy_generation_id,
                document_id=legacy_id,
                revision_id=legacy_revision_id,
            )
        )
        session.add(IndexCatalog(id=1, current_generation_id=legacy_generation_id))
        session.commit()
    original_write = vectors.write

    def fail(role, points):
        if role == "entities":
            raise RuntimeError("interrupted Qdrant write")
        original_write(role, points)

    with monkeypatch.context() as patch:
        patch.setattr(vectors, "write", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            storage.bootstrap(source)
    with Session(engine) as session:
        state = db.singleton(session)
        assert state["current_id"] is None and state["pending_id"]
        assert session.get(IndexCatalog, 1).current_generation_id == legacy_generation_id
    with pytest.raises(RuntimeError, match="unavailable"):
        with storage.read():
            pass
    generation = storage.bootstrap(source)
    result = storage.verify()
    print("SYNTHETIC initial", result)
    with storage.read() as (current, catalog):
        assert current == generation
        assert math_digest(catalog) == math_digest(source.catalog)
        assert catalog.nesting_rejected and catalog.versions["retired"] == 1
        assert "retired" not in catalog.concepts
    with storage.reader() as (current, session):
        assert current == generation
        dense = list(db.dense_rows(session))
        assert [row["source_id"] for row in dense] == [c["id"] for c, _ in source.chunks]
        assert all(
            row["vector"].tobytes() == vector.astype("<f8").tobytes()
            for row, (_, vector) in zip(dense, source.chunks, strict=True)
        )
    assert storage.bootstrap(source) == generation
    assert storage.append([], [], [], [], []) == generation
    row, chunk, entity = prepared(3)
    nodes, edges = graph_rows(row, entity, source.identity)
    args = ([row], [chunk], [entity], nodes, edges)
    with pytest.raises(ValueError, match="relationship"):
        storage.append([row], [chunk], [entity], nodes, [edges[0] | {"type": "SIMILAR_TO"}])
    assert storage.verify()["vector_counts"] == {"chunks": 5, "entities": 5}
    with monkeypatch.context() as patch:
        patch.setattr(vectors, "write", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            storage.append(*args)
    with Session(engine) as session:
        state = db.singleton(session)
        assert state["current_id"] == generation and state["pending_id"]
        assert session.get(IndexCatalog, 1).current_generation_id == legacy_generation_id
        assert session.get(SourceDocument, legacy_id).title == "Legacy"
    with pytest.raises(RuntimeError, match="unavailable"):
        with storage.read():
            pass
    new = storage.resume()
    assert new != generation
    assert storage.resume() == new
    assert storage.append(*args) == new
    with storage.read() as (current, catalog):
        assert current == new
        concept = catalog.concepts[catalog.by_members[tuple(f"entity-{i}" for i in range(1, 4))]]
        assert concept.version == 2
        assert catalog.nesting_rejected and catalog.versions["retired"] == 1
    with Session(engine) as session:
        assert (
            len(list(session.scalars(select(IndexMember).where(IndexMember.generation_id == new))))
            == 6
        )
        assert len(list(session.scalars(select(RevisionIndexAck)))) == 22
        assert session.get(IndexCatalog, 1).current_generation_id == legacy_generation_id
        assert not list(db.all_rows(session, schema.patch))
        assert session.get(SourceDocument, legacy_id).active_revision_id == legacy_revision_id
        assert session.get(EvidenceChunk, legacy_chunk_id).text == "legacy"
        raw = session.execute(
            select(schema.chunk.c.vector).where(schema.chunk.c.source_id == "chunk-W1")
        ).scalar_one()
        assert raw == source.chunks[0][1].astype("<f8").tobytes()
    doc, chunk, entity = prepared(4)
    nodes, edges = graph_rows(doc, entity, source.identity)
    entered = Event()

    def writer():
        entered.set()
        return storage.append([doc], [chunk], [entity], nodes, edges)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with storage.read():
            future = pool.submit(writer)
            assert entered.wait(5)
            sleep(0.25)
            assert not future.done()
        final = future.result(timeout=60)
    assert final != new
    print("SYNTHETIC final", storage.verify())
    vectors.client.close()
    driver.close()
    engine.dispose()
