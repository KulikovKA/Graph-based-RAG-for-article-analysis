"""GRAPH-1–6 на отдельном PostgreSQL и Neo4j, без моделей и Qdrant."""

import asyncio
import json
import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from neo4j import GraphDatabase
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session, sessionmaker
from tests.integration.test_repositories import engine  # noqa: F401
from tests.integration.test_scv2_storage_live import DENSE, RECIPE, Fixture, graph_rows, prepared

from app.api.auth import require_owner
from app.domain.explorer import GraphScope, Scope
from app.main import create_app
from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.explorer import SCV2Explorer
from app.scv2.graph import GraphStore, properties
from app.scv2.kernel import Entity, digest
from app.scv2.storage import Storage, generation_provenance
from app.services.auth import Principal
from app.services.conversations import ConversationService
from app.services.explorer import ExplorerService, _call
from app.storage.models import RunEvidence, User
from app.storage.repositories import OwnedRepository

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL") or not os.getenv("SCV2_TEST_NEO4J_URI"),
    reason="isolated PG and Neo4j required",
)


def test_graph_1_to_6(engine):  # noqa: F811
    driver = GraphDatabase.driver(
        os.environ["SCV2_TEST_NEO4J_URI"], auth=("neo4j", os.environ["SCV2_TEST_NEO4J_PASSWORD"])
    )
    graph = GraphStore(driver, "neo4j", "synthetic")
    assert not list(graph.rows("nodes")), "Dedicated empty Neo4j required"
    fixture = Fixture()
    identity = fixture.identity
    identity["source_generation"] = "initial"
    for doc in fixture.docs:
        doc["source_url"] = "https://openalex.org/" + doc["document_id"]
    for row in fixture.nodes:
        if row["label"] == "RELEXDocument":
            p = row["properties"]
            doc = next(d for d in fixture.docs if d["document_id"] == p["document_id"])
            row["properties"] = properties(doc, p["key"], identity)
    original = fixture.catalog.entities["entity-1"]
    profile = original.profile | {"entity_id": "entity-extra", "name": "synthetic"}
    extra = Entity.create(profile, json.loads(original.windows_json), original.vectors, RECIPE)
    nodes, edges = graph_rows(fixture.docs[0], extra, identity)
    fixture.nodes.extend(nodes[1:])
    fixture.edges.extend(edges)
    fact = dict(
        triple_id="fact-1",
        document_id="W1",
        relation_type="USES",
        head_id="entity-1",
        tail_id="entity-extra",
        evidence=[dict(document_id="W1", start=0, end=19, text="identical synthetic")],
    )
    props = properties(
        fact | {"source_relation": fact, "factual": True}, "synthetic:fact-1", identity
    )
    fixture.edges.append(
        dict(
            type="RELEX_REL",
            head="synthetic:entity-1",
            tail="synthetic:entity-extra",
            properties=props,
        )
    )
    _, _, _, _, manifest = fixture.load()
    manifest |= generation_provenance(identity)
    request = digest(["initial", identity["source_hashes"]])
    generation = db.stable_id("generation", request)
    graph.prepare()
    graph.write("nodes", fixture.graph_rows("nodes"))
    graph.write("edges", fixture.graph_rows("edges"))
    assert graph.digest() == (manifest["counts"], manifest["graph_digest"])
    with Session(engine) as session:
        session.execute(
            insert(schema.ledger).values(
                id=generation, request_hash=request, status="pending", manifest=manifest
            )
        )
        session.execute(
            insert(schema.generation).values(id=1, identity=identity, pending_id=generation)
        )
        mapping, _ = db.put_documents(session, fixture.docs, fixture.chunks, DENSE, generation)
        db.save_entities(session, fixture.catalog.entities.values(), mapping, generation)
        db.save_entities(session, [extra], mapping, generation)
        for cid, v in fixture.catalog.versions.items():
            session.execute(insert(schema.version).values(concept_id=cid, version=v))
        db.publish(session, generation, manifest)
    owner, stranger = uuid4(), uuid4()
    with Session(engine) as session, session.begin():
        session.add_all(User(id=u, email_normalized=f"{u}@example.test") for u in (owner, stranger))
        session.flush()
        chat = ConversationService(session).create(owner).id
        other = ConversationService(session).create(owner).id
        run, _ = OwnedRepository(session).accept_run(
            owner_id=owner,
            conversation_id=chat,
            idempotency_key="test",
            request_hash="a" * 64,
            expected_idea_version=0,
            content="synthetic",
            query="synthetic",
        )
        doc = mapping["W1"]
        chunk = (
            session.execute(select(schema.chunk).where(schema.chunk.c.source_document_id == "W1"))
            .mappings()
            .one()
        )
        eid = uuid4()
        session.add(
            RunEvidence(
                run_id=run.id,
                evidence_id=eid,
                document_id=doc["document_id"],
                revision_id=doc["revision_id"],
                chunk_id=chunk["chunk_id"],
                span_start=0,
                span_end=9,
                quoted_span="identical",
                source_url="https://openalex.org/W1",
                index_generation_id=generation,
            )
        )
        run.index_generation_id = generation
        run.evidence_snapshot_json = {
            "generation_id": str(generation),
            "sources": [
                dict(
                    document_id=str(doc["document_id"]),
                    revision_id=str(doc["revision_id"]),
                    title="Synthetic",
                    kind="article",
                    url="https://openalex.org/W1",
                    evidence_ids=[str(eid)],
                )
            ],
        }
        run.legacy_projection = True
        run.answer_json = {
            "matches": [
                {
                    "feature_id": "f1",
                    "document_id": str(doc["document_id"]),
                    "claims": [{"evidence_ids": [str(eid)]}],
                }
            ]
        }
        run.status, run.outcome = "completed", "analysis"
        run_id = run.id
    port = SCV2Explorer(Storage(engine, graph, None), sessionmaker(engine), b"isolated test")
    app = create_app(explorer=port)
    current = [owner]
    app.dependency_overrides[require_owner] = lambda: Principal(current[0], uuid4(), "csrf")
    client = TestClient(app)
    prefix = "/api/v1/explorer"

    def get(path, params, status=200):
        response = client.get(prefix + path, params=params)
        assert response.status_code == status, response.text
        return response.json()

    base = {"scope": "published", "graph_version": str(generation)}
    first = get("/search", {"scope": "published", "q": "identical", "limit": 1})
    assert first["next_cursor"] and first["truncated"]
    get("/search", {**base, "q": "identical", "limit": 1, "cursor": first["next_cursor"]})
    get("/search", {**base, "q": "identical", "limit": 2, "cursor": first["next_cursor"]}, 400)
    assert not get("/search", {**base, "q": "absent"})["nodes"]
    document = get(
        "/documents/" + str(doc["document_id"]), {**base, "revision_id": str(doc["revision_id"])}
    )
    assert {"synthetic:W1", "synthetic:entity-1"} <= {n["id"] for n in document["nodes"]}
    assert document["source"]["evidence_ids"]
    node = get("/nodes/synthetic:entity-1", base)
    svc = ExplorerService(port)
    assert (
        asyncio.run(svc.validate_context_ref(node["context_ref"], owner, chat))
        == "synthetic:entity-1"
    )
    page = get("/nodes/synthetic:entity-1/neighbors", {**base, "edge_type": "RELEX_MENTIONS"})
    assert page["edges"][0]["kind"] == "factual"
    ev = get("/evidence/" + page["edges"][0]["evidence_ids"][0], base)
    assert (ev["span_start"], ev["span_end"], ev["quoted_span"]) == (0, 9, "identical")
    relation = get("/nodes/synthetic:entity-1/neighbors", {**base, "edge_type": "RELEX_REL"})
    assert relation["edges"][0]["relation_type"] == "USES"
    evidence_id = relation["edges"][0]["evidence_ids"][0]
    ev = get("/evidence/" + evidence_id, base)
    assert (ev["span_start"], ev["span_end"], ev["quoted_span"]) == (0, 19, "identical synthetic")
    get("/evidence/" + str(uuid4()), base, 404)
    with driver.session() as session:
        broken = fact | {"evidence": [dict(document_id="W1", start=1, end=19, text="wrong")]}
        session.run(
            "MATCH ()-[r:RELEX_REL]->() SET r.source_relation_json=$value", value=json.dumps(broken)
        ).consume()
    get("/nodes/synthetic:entity-1/neighbors", {**base, "edge_type": "RELEX_REL"}, 503)
    with driver.session() as session:
        session.run(
            "MATCH ()-[r:RELEX_REL]->() SET r.source_relation_json=$value",
            value=props["source_relation_json"],
        ).consume()
    semantic = get(
        "/nodes/synthetic:entity-1/neighbors", {**base, "edge_type": "HAS_SHARED_CONCEPT"}
    )
    assert semantic["edges"] and all(
        e["kind"] == "semantic" and not e["evidence_ids"] for e in semantic["edges"]
    )
    path = get(
        "/paths", {**base, "source": "synthetic:W1", "target": "synthetic:entity-2", "max_hops": 3}
    )
    assert len(path["edges"]) == 3
    assert not get(
        "/paths", {**base, "source": "synthetic:W1", "target": "synthetic:entity-2", "max_hops": 1}
    )["edges"]
    get(
        "/paths",
        {**base, "source": "synthetic:W1", "target": "synthetic:entity-2", "max_hops": 4},
        422,
    )
    pinned = GraphScope(owner=owner, scope=Scope.PUBLISHED, run_id=None, version=str(generation))
    for visits, edges in [(1, 40), (100, 1)]:
        bounded = asyncio.run(
            port.paths(pinned, "synthetic:W1", "synthetic:entity-2", None, 3, visits, edges)
        )
        assert bounded is not None and bounded.more and not bounded.edges
    neighbors = get("/nodes/synthetic:entity-1/neighbors", {**base, "limit": 1})
    assert neighbors["next_cursor"]
    get(
        "/nodes/synthetic:entity-1/neighbors",
        {**base, "limit": 1, "cursor": neighbors["next_cursor"], "edge_type": "RELEX_REL"},
        400,
    )
    run_base = {"scope": "run", "run_id": str(run_id), "graph_version": str(generation)}
    ref = get("/nodes/document:" + str(doc["document_id"]), run_base)["context_ref"]
    assert asyncio.run(svc.validate_context_ref(ref, owner, chat))
    run_path = get(
        "/paths",
        {**run_base, "source": "feature:f1", "target": "document:" + str(doc["document_id"])},
    )
    assert run_path["edges"][0]["evidence_ids"] == [str(eid)]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(svc.validate_context_ref(ref, owner, other))
    assert exc.value.status_code == 404
    current[0] = stranger
    with pytest.raises(HTTPException) as exc:
        asyncio.run(svc.validate_context_ref(ref, stranger, chat))
    assert exc.value.status_code == 400
    get("/search", run_base, 404)
    get("/evidence/" + str(eid), run_base, 404)
    get("/search", {**base, "q": "identical", "limit": 1, "cursor": first["next_cursor"]}, 400)
    current[0] = owner
    request2 = digest(["delta", str(generation)])
    next_gen = db.stable_id("generation", request2)
    new_doc, new_chunk, new_entity = prepared(99)
    new_doc["source_url"] = "https://openalex.org/W99"
    new_doc["title"] = "New generation only"
    nodes, edges = graph_rows(new_doc, new_entity, identity)
    graph.write("nodes", nodes)
    graph.write("edges", edges)
    counts, graph_digest = graph.digest()
    manifest2 = manifest | {
        "parent": str(generation),
        "request_hash": request2,
        "counts": counts,
        "graph_digest": graph_digest,
        "corpus_digest": db.corpus_digest(
            fixture.docs + [new_doc], fixture.chunks + [new_chunk], DENSE
        ),
    }
    with Session(engine) as session:
        session.execute(
            insert(schema.ledger).values(
                id=next_gen,
                parent_id=generation,
                request_hash=request2,
                status="pending",
                manifest=manifest2,
            )
        )
        session.execute(update(schema.generation).values(pending_id=next_gen))
        new_mapping, _ = db.put_documents(session, [new_doc], [new_chunk], DENSE, next_gen)
        db.save_entities(session, [new_entity], new_mapping, next_gen)
        db.publish(session, next_gen, manifest2)
    get("/search", {**base, "q": "identical", "limit": 1, "cursor": first["next_cursor"]}, 409)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_call(port.node(pinned, "synthetic:entity-1")))
    assert exc.value.status_code == 409
    assert get("/search", {"scope": "published", "q": "identical"})["graph_version"] == str(
        next_gen
    )
    assert get("/search", {"scope": "published", "q": "New generation only"})["documents"]
    get("/evidence/" + evidence_id, {"scope": "published", "graph_version": str(next_gen)}, 404)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(svc.validate_context_ref(node["context_ref"], owner, chat))
    assert exc.value.status_code == 409
    assert get("/evidence/" + str(eid), run_base)["quoted_span"] == "identical"
    current[0] = stranger
    get("/search", run_base, 404)
    current[0] = owner
    with driver.session() as session:
        session.run("MATCH ()-[r:RELEX_MENTIONS]->() DELETE r").consume()
    get("/search", {"scope": "published", "q": "identical"}, 503)
    assert get("/evidence/" + str(eid), run_base)["quoted_span"] == "identical"
    driver.close()
