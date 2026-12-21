"""Синтетическое хранилище, реальные ядра поиска и проверки provenance."""

import hashlib
import json
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from app.frozen import search
from app.frozen.bm25 import BM25
from app.frozen.index import GENERATION, SOURCE_COMMIT, projection
from app.frozen.kernels import graph_retrieval as bfs
from app.frozen.kernels.entity_linking_v2 import (
    LinkingPolicy,
    Similarities,
    merge_mentions,
    rank_mentions,
)
from app.frozen.kernels.fusion import fuse_batch
from app.frozen.parity import compare, fingerprints
from app.scv2.import_corpus200 import FINGERPRINT, HASHES, SOURCE_GENERATION
from app.scv2.import_corpus200 import NAMESPACE as NS


def test_channels():
    chunks = [dict(id=str(n), text="Protein_kinase β") for n in range(202)]
    idx = BM25(chunks)
    one = idx.scores("protein")
    assert one[0] > 0 and idx.scores("ＰＲＯＴＥＩＮ protein") == [2 * s for s in one]
    assert idx.scores("β") == [0] * 202
    rows = search.ranked(chunks, [0.8] * 202, dense=True)
    assert len(rows) == 200 and [x["id"] for x in rows[:3]] == ["0", "1", "10"]
    assert not search.ranked(chunks, [0.799999] * 202, dense=True)
    assert not search.ranked(chunks, [0] * 202, dense=False)


def test_unique_ranks_and_first_window():
    a, b, c = [dict(document_id=k, id=k) for k in "abc"]
    (rows,) = fuse_batch([[b, b, a], [a, c, b]], [(30, (0.25, 1.0))])
    scores = {r["id"]: r["score"] for r in rows}
    assert scores == {"a": 0.25 / 32 + 1 / 31, "b": 0.25 / 31 + 1 / 33, "c": 1 / 32}
    (ties,) = fuse_batch([[b, a], [dict(a, id="other"), b]], [(30, (1, 1))])
    assert [r["id"] for r in ties] == ["a", "b"]


def test_linking():
    names = np.array([[0.799999] + [0.8] * 11] * 2)
    contexts = np.zeros_like(names)
    contexts[:, 0] = 1
    ranks = rank_mentions(Similarities(names, contexts), LinkingPolicy(0.8, 0.5, 10))
    assert merge_mentions(ranks) == [(i, 0, 0.4) for i in range(1, 11)]


class Tokenizer:
    def to_str(self):
        return ""

    @classmethod
    def from_str(cls, _):
        return cls()

    def no_truncation(self):
        pass

    def encode(self, text):
        return SimpleNamespace(ids=[1])


class Fake:
    lineage = frozenset({SOURCE_GENERATION})
    active = False
    calls = 0
    generation = GENERATION
    bad = False
    timeout = False
    empty = False
    tokenizer = Tokenizer()
    vectors = None

    def __init__(self):
        text = "RNA uses ATP."
        shared = dict(namespace=NS, fingerprint=FINGERPRINT)
        self.doc = dict(
            shared,
            document_id="doc",
            key=NS + ":doc",
            revision_id="rev",
            text=text,
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
        self.graph = SimpleNamespace(driver=self, database="neo4j", namespace=NS)
        self.ner = self
        self.nodes = [dict(shared, key=NS + ":" + k, entity_id=k, document_id="doc") for k in "ab"]
        self.docs = {"doc": dict(text_hash=self.doc["text_sha256"], source_revision="rev")}
        self.matrix = self.vector()[None, :]
        self.chunks = [
            dict(
                id="chunk",
                start=0,
                end=len(text),
                text=text,
                document_id="doc",
                text_sha256=self.doc["text_sha256"],
            )
        ]
        self.lexical = BM25(self.chunks)

    def vector(self):
        return np.eye(1, 384)[0]

    def embed(self, texts):
        assert self.active and len(texts) == 1
        return self.matrix

    def analyze(self, text):
        self.calls += 1
        return dict(
            text=text,
            mentions=[]
            if self.empty
            else [dict(surface_text="RNA", start=0, end=3, mention_id="m")],
        )

    def entities(self, session, store):
        assert self.active
        return [
            SimpleNamespace(document_id="doc", entity_id="a", vectors=np.stack([self.vector()] * 2))
        ]

    def mapping(self, did):
        assert self.active
        return self.docs[did]

    @contextmanager
    def reader(self):
        self.active = True
        try:
            yield self.generation, self
        finally:
            self.active = False

    def session(self, **kwargs):
        assert kwargs["default_access_mode"] == "READ"
        if self.timeout:
            raise TimeoutError()
        return nullcontext(self)

    def begin_transaction(self, timeout):
        assert timeout == 10
        return nullcontext(self)

    def run(self, query, **kw):
        assert self.active and kw["namespace"] == NS
        if query == bfs._GENERATION_QUERY:
            return [
                dict(
                    fingerprint=FINGERPRINT,
                    generation=SOURCE_GENERATION,
                    catalog_sha256=HASHES["catalog.json"],
                )
            ]
        if query == bfs._V2_NODE_QUERY:
            return [dict(node=self.nodes[0], labels=["RELEXEntity"])]
        if query == search._DOCUMENT_QUERY:
            return [dict(document=self.doc)] if kw["document_ids"] else []
        assert query == bfs._V2_ENTITY_ADJACENCY and kw["limit"] == 50
        if kw["key"] != self.nodes[0]["key"]:
            return []
        window = dict(
            window_id="w",
            document_id="doc",
            text=self.doc["text"],
            start=1 if self.bad else 0,
            end=13,
        )
        src = dict(
            triple_id="t",
            relation_type="USES",
            head_id="a",
            tail_id="b",
            document_id="doc",
            evidence=[window],
        )
        props = dict(
            namespace=NS,
            fingerprint=FINGERPRINT,
            key=NS + ":edge",
            head_id="a",
            tail_id="b",
            document_id="doc",
            triple_id="t",
            relation_type="USES",
            source_relation_json=json.dumps(src),
        )
        return [
            dict(
                head=self.nodes[0],
                tail=self.nodes[1],
                head_labels=["RELEXEntity"],
                tail_labels=["RELEXEntity"],
                kind="RELEX_REL",
                properties=props,
            )
        ]


@pytest.fixture
def engine(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(search, "Corpus", lambda session, vectors: session)
    return search.FrozenSearch(fake, fake, initial_only=True), fake


def test_synthetic(engine):
    service, db = engine
    assert service.search("RNA", "en", "hybrid")["rrf"][0]["id"] == "chunk"
    assert db.calls == 0
    r = service.search("RNA", "en", "hybrid_graph")
    assert not db.active and len(r["trace"]["paths"]) == 1
    assert r["rrf"][0]["id"] == r["channels"]["graph"][0]["id"]
    assert (
        r["trace"]["paths"][0]["evidence"]["edges"][0]["source_relations"][0]["source_triple_id"]
        == "t"
    )
    assert r["rrf"][0]["score"] == 0.25 / 31 + 1 / 31
    db.bad = True
    with pytest.raises(ValueError, match="evidence"):
        service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
    db.bad = False
    db.empty = True
    empty = service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
    assert empty["profile"] == "hybrid_graph" and not empty["trace"]["seeds"]


def test_explicit_failure(engine):
    service, db = engine
    db.timeout = True
    with pytest.raises(search.GraphUnavailable):
        service.search("RNA", "en", "hybrid_graph")
    assert not db.active
    r = service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
    assert (r["profile"], r["status"], r["graph_failure"]) == ("hybrid", "degraded", "TimeoutError")
    db.generation = "foreign"
    with pytest.raises(ValueError):
        service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)


def test_reference_mismatch(engine):
    service, db = engine
    ref = dict(generation=GENERATION, research=SOURCE_COMMIT, question="RNA")
    for profile in ("hybrid", "hybrid_graph"):
        ref[profile] = fingerprints(service.search("RNA", "en", profile))
    assert not compare(service, ref)
    ref["hybrid"]["rrf"]["sha256"] = "wrong"
    assert compare(service, ref) == ["hybrid.rrf"]


def test_projection_read_only():
    def request(method, path):
        assert method == "GET"
        return dict(
            points_count=0, config=dict(params=dict(vectors=dict(size=384, distance="Dot")))
        )

    with pytest.raises(ValueError):
        projection(SimpleNamespace(request=request), "chunks", 271)


def test_query_context_is_s1():
    from app.frozen.kernels.contexts import QueryContexts

    text = "First. Before. RNA matters. After. Last."
    start = text.index("RNA")
    analysis = dict(text=text, mentions=[dict(surface_text="RNA", start=start, end=start + 3)])
    assert QueryContexts(Tokenizer())(analysis) == ["RNA. Before. RNA matters. After."]
    analysis["mentions"][0]["end"] += 1
    with pytest.raises(ValueError):
        QueryContexts(Tokenizer())(analysis)


def test_seeds_and_budget(monkeypatch):
    def traversal(graph, seeds, docs, lineage):
        assert len(seeds) == 32
        raise TimeoutError

    monkeypatch.setattr(search, "traversal", traversal)
    with pytest.raises(TimeoutError):
        search.graph_channel("RNA", None, {}, dict(seeds=list(range(50))))


def test_ner_failure_and_bypass(engine, monkeypatch):
    service, db = engine

    def unavailable(text):
        raise ConnectionError("offline")

    monkeypatch.setattr(db, "analyze", unavailable)
    r = service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
    assert r["graph_failure"] == "E3:ConnectionError" and r["profile"] == "hybrid"
    assert service.search("RNA", "en", "hybrid")["status"] == "ok"
    monkeypatch.setattr(search, "translate", lambda *a, **kw: unavailable(""))
    with pytest.raises(ConnectionError, match="offline"):
        service.search("RNA", "ru", "hybrid_graph", allow_hybrid=True)
    assert not db.active


def test_reverse_fact(engine, monkeypatch):
    service, db = engine
    original = db.run

    def reverse(query, **kw):
        rows = original(query, **kw)
        if rows and query == bfs._V2_ENTITY_ADJACENCY:
            row = rows[0]
            row["head"], row["tail"] = row["tail"], row["head"]
            row["properties"].update(head_id="b", tail_id="a")
        return rows

    monkeypatch.setattr(db, "run", reverse)
    edge = service.search("RNA", "en", "hybrid_graph")["trace"]["paths"][0]["path"]["edges"][0]
    assert (
        edge["traversed_reverse"]
        and edge["head_key"] == NS + ":b"
        and edge["tail_key"] == NS + ":a"
    )


@pytest.mark.parametrize("kind", ["generation", "fingerprint", "revision", "entity", "catalog"])
def test_integrity_never_falls_back(engine, monkeypatch, kind):
    service, db = engine
    original = db.run

    def corrupt(query, **kw):
        rows = original(query, **kw)
        if query == bfs._GENERATION_QUERY and kind in ("generation", "fingerprint", "catalog"):
            rows[0]["catalog_sha256" if kind == "catalog" else kind] = "foreign"
        if query == search._DOCUMENT_QUERY and kind == "revision":
            rows[0]["document"]["revision_id"] = "foreign"
        if query == bfs._V2_NODE_QUERY and kind == "entity":
            rows[0]["node"]["fingerprint"] = "foreign"
        return rows

    monkeypatch.setattr(db, "run", corrupt)
    with pytest.raises(ValueError):
        service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
    assert not db.active


def test_invalid_ner_is_not_an_outage(engine, monkeypatch):
    service, db = engine

    def invalid(_):
        raise ValueError("span")

    monkeypatch.setattr(db, "analyze", invalid)
    with pytest.raises(ValueError, match="span"):
        service.search("RNA", "en", "hybrid_graph", allow_hybrid=True)
