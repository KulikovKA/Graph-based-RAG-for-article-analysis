import asyncio
import hashlib
import importlib
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.integrations.shared_concepts import SharedConceptsSearch, _safe_url, _VerifiedFinder


def config():
    return dict(
        NAMESPACE="ns",
        GENERATION="gen",
        CATALOG_SHA256="a" * 64,
        GRAPH_FINGERPRINT="fp",
        RESEARCH_ROOT=".",
    )


def test_env_disabled_and_missing(monkeypatch):
    monkeypatch.delenv("SHARED_CONCEPTS_ENABLED", raising=False)
    assert SharedConceptsSearch.from_env() is None
    monkeypatch.setenv("SHARED_CONCEPTS_ENABLED", "true")
    with pytest.raises(ValueError):
        SharedConceptsSearch.from_env()


def test_preserves_ranked_provenance_and_reuses_runtime(monkeypatch):
    monkeypatch.setattr(
        "app.integrations.shared_concepts._research_imports", lambda root: nullcontext()
    )
    adapter = SharedConceptsSearch(config())
    adapter._inventory = {}
    edge = dict(
        key="edge",
        type="RELEX_REL",
        head_key="ns:a",
        tail_key="ns:b",
        relation_type="related",
        traversed_reverse=False,
        document_id="https://openalex.org/W1",
    )
    path = dict(
        path_id="p",
        seed_key="ns:a",
        node_keys=["ns:a", "ns:b"],
        document_ids=["https://openalex.org/W1"],
        edges=[edge],
    )
    window = dict(
        path_edge_key="edge",
        source_triple_id="t",
        source_head_id="a",
        source_tail_id="b",
        document_id="https://openalex.org/W1",
        revision_id="rev",
        text_sha256="b" * 64,
        source_url="https://openalex.org/W1",
        title="Title",
        window_id="w",
        start=1,
        end=3,
        text="ёж",
    )
    calls = []

    def stages(text, policy, analyzer, linker, retriever, extractor):
        calls.append((text, policy))
        return {
            "retrieval": {"namespace": "ns", "graph_fingerprint": "fp", "truncated": False},
            "ranking": {"paths": [dict(path=path, evidence=window, score=1, rank=1)]},
        }

    module = SimpleNamespace(
        SEARCH_PROFILE=SimpleNamespace(linking="baseline"),
        search_stages=stages,
        describe_evidence=lambda bundle: [bundle.copy()],
    )
    driver = SimpleNamespace(close=lambda: calls.append("closed"))
    loads = []

    def load():
        loads.append(True)
        return module, None, None, None, None, driver

    monkeypatch.setattr(adapter, "_load", load)
    result = asyncio.run(adapter.search("question"))
    asyncio.run(adapter.search("question 2"))
    assert len(loads) == 1
    assert calls[:2] == [("question", "baseline"), ("question 2", "baseline")]
    assert result.paths[0].evidence[0].model_dump() == window
    assert result.paths[0].edges[0].source == "ns:a"
    assert result.paths[0].document_ids == ["https://openalex.org/W1"]
    adapter.close()
    assert calls[-1] == "closed"


def test_empty_fingerprint_and_forbidden_edge(monkeypatch):
    monkeypatch.setattr(
        "app.integrations.shared_concepts._research_imports", lambda root: nullcontext()
    )
    adapter = SharedConceptsSearch(config())
    adapter._inventory = {}
    retrieval = {"namespace": "ns", "graph_fingerprint": "fp", "truncated": False}
    ranking = {"paths": []}
    module = SimpleNamespace(
        SEARCH_PROFILE=SimpleNamespace(linking=None),
        search_stages=lambda *args: {"retrieval": retrieval, "ranking": ranking},
    )
    monkeypatch.setattr(adapter, "_load", lambda: (module, None, None, None, None, None))
    assert asyncio.run(adapter.search("empty")).paths == []
    retrieval["graph_fingerprint"] = "wrong"
    with pytest.raises(ValueError):
        asyncio.run(adapter.search("wrong"))
    retrieval["graph_fingerprint"] = "fp"
    ranking["paths"] = [{"path": {"edges": [{"type": "SIMILAR_TO"}]}}]
    with pytest.raises(ValueError):
        asyncio.run(adapter.search("forbidden"))


def test_verified_loader_uses_source_and_rejects_modified_file(tmp_path: Path):
    source = tmp_path / "scv2_fixture.py"
    source.write_text("value = 7\n", encoding="utf-8")
    data = source.read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    finder = _VerifiedFinder({"scv2_fixture": (source, blob, False)})
    try:
        with patch.object(sys, "meta_path", [finder, *sys.meta_path]):
            module = importlib.import_module("scv2_fixture")
            assert module.value == 7
            sys.modules.pop("scv2_fixture")
            source.write_text("value = 8\n", encoding="utf-8")
            with pytest.raises(ValueError):
                importlib.import_module("scv2_fixture")
            with pytest.raises(ModuleNotFoundError):
                finder.find_spec("cgraph.unchecked")
    finally:
        sys.modules.pop("scv2_fixture", None)


def test_source_url_allowlist():
    assert _safe_url("https://openalex.org/W123") == "https://openalex.org/W123"
    for value in (
        "http://openalex.org/W123",
        "https://openalex.org.evil/W1",
        "https://openalex.org:8443/W1",
        "https://dx.doi.org/10.1/test",
        "javascript:alert(1)",
    ):
        assert _safe_url(value) is None


def test_contract_rejects_bad_offsets_and_navigation():
    from pydantic import ValidationError

    from app.domain.shared_concepts import SharedConceptsEdge, SharedConceptsEvidence

    with pytest.raises(ValidationError):
        SharedConceptsEdge(
            key="k",
            kind="SIMILAR_TO",
            namespace="ns",
            source="a",
            target="b",
            relation_type=None,
            traversed_reverse=False,
            document_id=None,
        )
    with pytest.raises(ValidationError):
        SharedConceptsEvidence(
            path_edge_key="k",
            source_triple_id="t",
            source_head_id="a",
            source_tail_id="b",
            document_id="d",
            revision_id="r",
            text_sha256="b" * 64,
            source_url=None,
            title=None,
            window_id="w",
            start=1,
            end=3,
            text="x",
        )
