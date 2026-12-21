"""Синтетический инкремент. Только отдельные, пустые PG, Qdrant и Neo4j."""

import os
import re
from collections import Counter
from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pytest
from neo4j import GraphDatabase
from sqlalchemy import create_engine, func, select

from app.article_delta import inference as infer
from app.article_delta import relations
from app.article_delta.pipeline import (
    DENSE_RECIPE,
    ENTITY_RECIPE,
    Abstract,
    ArticleDelta,
    prepare,
    recipe,
)
from app.frozen import index
from app.frozen.search import FrozenSearch
from app.scv2 import database as db
from app.scv2.graph import GraphStore, dumps
from app.scv2.import_corpus200 import (
    FINGERPRINT,
    HASHES,
    NAMESPACE,
    SOURCE_COMMIT,
    SOURCE_GENERATION,
)
from app.scv2.kernel import Catalog, Config
from app.scv2.state import math_digest
from app.scv2.storage import Storage
from app.scv2.vectors import VectorStore


class Tokens:
    def encode(self, text, **kwargs):
        offsets = [m.span() for m in re.finditer(r"\S+", text)]
        return SimpleNamespace(ids=[1] * len(offsets), offsets=offsets)

    def no_padding(self):
        pass

    def no_truncation(self):
        pass

    def to_str(self):
        return ""

    @classmethod
    def from_str(cls, _):
        return cls()


class Models:
    tokenizer = Tokens()
    calls = 0

    def ner(self, doc, _):
        self.calls += 1
        mentions = []
        for name in ("RNA", "ATP"):
            start = doc["text"].index(name)
            end = start + 3
            eid = [doc["document_id"], doc["revision_id"], start, end, "OBJECT", "E3"]
            mentions.append(
                dict(
                    start=start,
                    end=end,
                    surface_text=name,
                    ner_label_hint="OBJECT",
                    score=0.9,
                    configuration="E3",
                    mention_id="m:" + relations.digest(eid),
                    model_identifier=recipe()["ner"]["model"],
                    contract_version=infer.CONTRACT_VERSION,
                    normalized_form=name,
                    lemma=name,
                    tokens=[],
                    abbreviation_candidates=[],
                    **{k: doc[k] for k in ("document_id", "revision_id", "source_reference")},
                )
            )
        return dict(mentions=mentions, abbreviations=[])

    def relations(self, doc, ner):
        entities = infer.entities_for(doc, ner["mentions"])
        (window,) = relations.make_windows(doc, entities, lambda _: True)
        a, b = [
            {k: e[k] for k in ("start", "end")} | dict(text=e["surface_text"]) for e in entities
        ]
        raw = [
            dict(
                window=window,
                predictions=[
                    dict(head=a, tail=b, relation=relations.PREDICATES["USES"], score=0.7)
                ],
            )
        ]
        return dict(
            entities=entities,
            raw_windows=raw,
            relations=relations.mapped_relations(raw, entities),
            raw_relation_count=1,
        )

    def embed(self, texts):
        return np.stack([np.eye(1, 384, k=int(t.startswith("ATP")))[0] for t in texts])


class QueryCPU:
    tokenizer = Tokens()
    embed = Models.embed

    @property
    def ner(self):
        return self

    def analyze(self, text):
        return dict(text=text, mentions=[dict(mention_id="m", surface_text="RNA", start=0, end=3)])


def article(i):
    return Abstract(
        f"W{i}",
        "Synthetic",
        f"RNA uses ATP in experiment {i}.",
        f"https://example.test/{i}",
        "CC0",
        "en",
    )


class Initial:
    def __init__(self):
        cfg = Config.from_dict(
            dict(ec=dict(name=0.91, context=0.87), cc=dict(name=0.93, context=0.90), delta="1/20")
        )
        self.identity = dict(
            config=cfg.to_dict(),
            namespace="synthetic",
            recipe_hash=ENTITY_RECIPE,
            threads=1,
            graph_namespace=NAMESPACE,
            graph_fingerprint=FINGERPRINT,
            dense_recipe=DENSE_RECIPE,
            source_hashes={"fixture": "APP-AIR-001/1"},
            source_generation=SOURCE_GENERATION,
            source_commit=SOURCE_COMMIT,
        )
        self.docs, self.chunks, entities, self.nodes, self.edges = prepare(
            [article(1).document()], Models(), self.identity
        )
        self.catalog = Catalog(entities, cfg, "synthetic", ENTITY_RECIPE)
        self.identity["config_hash"] = self.catalog.config_hash
        self.nodes[0]["properties"].update(
            scv2_generation=SOURCE_GENERATION, scv2_catalog_sha256=HASHES["catalog.json"]
        )

    def graph_rows(self, kind):
        return sorted(getattr(self, kind), key=lambda row: row["properties"]["key"])

    def load(self):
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
                corpus_digest=db.corpus_digest(self.docs, self.chunks, DENSE_RECIPE),
            ),
        )


def test_payload():
    initial = Initial()
    assert len(initial.nodes) == 3 and len(initial.edges) == 3
    edge = initial.edges[-1]["properties"]
    assert edge["factual"] and edge["revision_id"] == initial.docs[0]["revision_id"]
    assert "source_relation_json" in edge and "evidence_json" in edge


@pytest.mark.skipif(os.getenv("AIR_DELTA_TEST") != "1", reason="Требуется изолированный стенд")
def test_append_and_recover(monkeypatch, tmp_path):
    url = os.environ["SCV2_TEST_DATABASE_URL"]
    assert url.endswith("@127.0.0.1:35432/air_delta_test")
    engine = create_engine(url)
    driver = GraphDatabase.driver(
        "bolt://127.0.0.1:37687", auth=("neo4j", os.environ["SCV2_TEST_NEO4J_PASSWORD"])
    )
    graph = GraphStore(driver, "neo4j", NAMESPACE)
    vectors = VectorStore("http://127.0.0.1:36333")
    try:
        storage = Storage(engine, graph, vectors)
        initial = Initial()
        monkeypatch.setattr(index, "HASHES", initial.identity["source_hashes"])
        first = storage.bootstrap(initial)
        search = FrozenSearch(storage, QueryCPU())
        before = search.search("RNA", "en", "hybrid_graph")
        assert len(before["rrf"]) == 1
        old = search.index
        job = ArticleDelta(storage)
        job.models = Models()
        assert job.append([]) == job.append([article(1)]) == first and job.models.calls == 0
        from dataclasses import replace

        assert job.append([replace(article(1), document_id="W900")]) == first
        assert job.models.calls == 0
        with pytest.raises(ValueError, match="ревизии"):
            job.append([replace(article(1), text="Changed abstract")])
        import httpx

        from app.article_delta.offline import Scope, execute
        from app.integrations.openalex import OpenAlexClient

        scope = Scope("", ("W2",), 5, "2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00")
        calls = []

        def fetch(request):
            calls.append(request.url.path)
            doc = article(2)
            return httpx.Response(
                200,
                json=dict(
                    id="https://openalex.org/W2",
                    display_name=doc.title,
                    language="en",
                    type="article",
                    abstract_inverted_index={word: [i] for i, word in enumerate(doc.text.split())},
                    primary_location=dict(
                        is_oa=True, license="cc-by", landing_page_url=doc.source_url
                    ),
                ),
            )

        client = OpenAlexClient(httpx.AsyncClient(transport=httpx.MockTransport(fetch)))
        original = vectors.write

        def fail(role, points):
            if role == "entities":
                raise RuntimeError("interrupted")
            original(role, points)

        with monkeypatch.context() as patch:
            patch.setattr(vectors, "write", fail)
            with pytest.raises(RuntimeError, match="interrupted"):
                execute(storage, job, client, scope, "fixture-run", tmp_path)
        assert job.models.calls == 1
        from app.scv2 import schema
        from app.storage.models import RevisionIndexAck

        with engine.connect() as conn:
            state = db.singleton(conn)
            assert state["current_id"] == first and state["pending_id"]
            assert conn.scalar(select(func.count()).select_from(schema.patch)) > 0
        with pytest.raises(RuntimeError):
            search.search("RNA", "en", "hybrid")
        fresh = Storage(engine, graph, vectors)
        resumed = ArticleDelta(fresh)
        resumed.models = Models()
        outcome = execute(fresh, resumed, client, scope, "fixture-run", tmp_path)
        from uuid import UUID

        second = UUID(outcome["generation"])
        assert resumed.models.calls == 0 and len(calls) == 1
        assert execute(fresh, resumed, client, scope, "fixture-run", tmp_path) == outcome
        assert len(calls) == 1
        assert second != first and job.append([article(2)]) == second and job.models.calls == 1
        after = search.search("RNA", "en", "hybrid_graph")
        assert (
            search.index is not old
            and len(after["rrf"]) == 2
            and len(search.index.lexical.rows) == 2
        )
        assert {r["document_id"] for r in after["channels"]["graph"]} == {"W1", "W2"}
        with fresh.read() as (gid, catalog):
            assert gid == second and any(len(c.documents) == 2 for c in catalog.concepts.values())
        with pytest.raises(RuntimeError, match="Родительское"):
            storage.append(
                *prepare([article(3).document()], Models(), initial.identity), expected_parent=first
            )
        with pytest.raises(ValueError, match="другая generation"):
            with search.operation("RNA", "en", "hybrid", expected_generation=first):
                pytest.fail("Недопустимый lease")
        third = job.append([article(3)])
        assert third != second
        from uuid import uuid4

        from app.services.frozen_context import retrieve

        output = retrieve(search, "RNA", "en", "hybrid_graph", third, uuid4(), uuid4(), False, None)
        assert output.snapshot["generation_id"] == str(third)
        assert {r["external_id"] for r in output.snapshot["evidence"]} == {"W1", "W2", "W3"}
        assert all(r["graph"] for r in output.snapshot["frozen"]["windows"])
        assert len(search.search("RNA", "en", "hybrid")["rrf"]) == 3
        assert len(FrozenSearch(fresh, QueryCPU()).search("RNA", "en", "hybrid_graph")["rrf"]) == 3
        with fresh.reader() as (current, session):
            assert current == third
            assert session.scalar(select(func.count()).select_from(schema.patch)) == 0
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(RevisionIndexAck)
                    .where(RevisionIndexAck.projection_version == str(third))
                )
                == 6
            )
            assert (
                next(db.dense_rows(session))["vector"].tobytes() == initial.chunks[0][1].tobytes()
            )
        assert fresh.verify()["vector_counts"] == dict(chunks=3, entities=6)
        with pytest.raises(ValueError, match="Corpus200"):
            FrozenSearch(fresh, QueryCPU(), initial_only=True).search("RNA", "en", "hybrid")
    finally:
        driver.close()
        engine.dispose()
        vectors.client.close()
