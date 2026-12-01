import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "scv2_benchmark", Path(__file__).parents[2] / "scripts/benchmark_scv2_translation.py"
)
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)


def test_score_counts_paths_and_unique_documents():
    paths = [
        SimpleNamespace(document_ids=["other"]),
        SimpleNamespace(document_ids=["a", "a"]),
        SimpleNamespace(document_ids=["a", "b"]),
    ]
    assert b.score(paths, {"a", "b", "c"}, 2) == {"recall": 1 / 3, "mrr": 0.5, "hit_rate": 1.0}
    assert b.score(paths, {"a", "b", "c"}, 3)["recall"] == 2 / 3
    assert b.score([], {"a"}, 5) == {"recall": 0.0, "mrr": 0.0, "hit_rate": 0.0}


def test_real_annotation_and_russian_pairs():
    if not b.DEFAULT_GOLD.exists():
        pytest.skip("Закреплённый checkout RESEARCH отсутствует")
    pairs = b.load_pairs(b.DEFAULT_GOLD, b.RUSSIAN)
    assert len(pairs) == 30
    assert [sum(p["group"] == group for p in pairs) for group in "ABCD"] == [8, 7, 10, 5]


def test_hash_and_id_mismatch_rejected(tmp_path, monkeypatch):
    gold = tmp_path / "gold.jsonl"
    gold.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        b.load_pairs(gold, b.RUSSIAN)
    monkeypatch.setattr(b, "GOLD_SHA256", hashlib.sha256(gold.read_bytes()).hexdigest())
    gold.write_text(json.dumps({"question_id": "unexpected"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(b, "GOLD_SHA256", hashlib.sha256(gold.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="Состав"):
        b.load_pairs(gold, b.RUSSIAN, hashlib.sha256(gold.read_bytes()).hexdigest())


def test_limit_requires_explicit_all():
    assert b.arguments([]).limit is None
    assert b.arguments(["--limit", "2"]).limit == 2
    assert b.arguments(["--all"]).all
    for args in (["--limit", "30"], ["--limit", "0"], ["--k", "6"], ["--all", "--limit", "1"]):
        with pytest.raises(SystemExit):
            b.arguments(args)


def test_paired_search_and_diagnostic_separation():
    class Translator:
        async def prepare(self, text):
            return SimpleNamespace(
                search_text="prepared:" + text, language="ru" if text == "русский" else "en"
            )

    class Search:
        def __init__(self):
            self.calls = []

        async def search(self, text):
            self.calls.append(text)
            docs = ["a"] if text.endswith("english") else []
            return SimpleNamespace(
                paths=[SimpleNamespace(document_ids=docs, evidence=[])],
                identity={"generation": "g"},
            )

    pairs = [
        {"id": "1", "group": "A", "en": "english", "ru": "русский", "gold": {"a"}},
        {"id": "2", "group": "D", "en": "english", "ru": "русский", "gold": {"a"}},
    ]
    search = Search()
    result = asyncio.run(b.evaluate(pairs, search, Translator()))
    assert search.calls == ["prepared:english", "prepared:русский"] * 2
    assert result["summary"]["en"]["reviewed_ABC"]["recall"] == 1
    assert result["summary"]["ru"]["diagnostic_D"]["recall"] == 0
    assert result["summary"]["en"]["reviewed_ABC"]["count"] == 1


@pytest.fixture(autouse=True)
def fake_rss_sampler(monkeypatch):
    class Sampler:
        peak = 123

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(b, "RSSSampler", Sampler)


def test_navigation_does_not_count_as_evidence():
    paths = [SimpleNamespace(document_ids=["a"], evidence=[])]
    assert b.score(paths, {"a"}, 5)["hit_rate"] == 1
    assert b.score(paths, {"a"}, 5, evidence_only=True)["hit_rate"] == 0
    paths[0].evidence = [SimpleNamespace(document_id="a")]
    assert b.score(paths, {"a"}, 5, evidence_only=True)["hit_rate"] == 1


def test_invalid_translation_records_zero_and_continues():
    class InvalidTranslation(Exception):
        code = "TRANSLATION_VALIDATION_FAILED"

    class Translator:
        async def prepare(self, text):
            if text == "bad":
                raise InvalidTranslation("private details")
            return SimpleNamespace(search_text=text, language="ru" if text == "ok" else "en")

    class Search:
        async def search(self, text):
            return SimpleNamespace(
                paths=[SimpleNamespace(document_ids=["a"], evidence=[])],
                identity={"generation": "g"},
            )

    pairs = [
        {"id": "1", "group": "A", "en": "english", "ru": "bad", "gold": {"a"}},
        {"id": "2", "group": "A", "en": "english", "ru": "ok", "gold": {"a"}},
    ]
    report = asyncio.run(b.evaluate(pairs, Search(), Translator()))
    rows = report["questions"]["ru"]
    assert rows[0]["error_code"] == "TRANSLATION_VALIDATION_FAILED"
    assert rows[0]["recall"] == rows[0]["evidence_recall"] == 0
    assert rows[1]["recall"] == 1
    assert report["summary"]["ru"]["reviewed_ABC"]["error_count"] == 1
    assert report["summary"]["ru"]["reviewed_ABC"]["recall"] == 0.5
    assert "private details" not in str(report)


def test_disabled_translation_closes_adapter(monkeypatch):
    import sys
    import types

    closed = []
    search = SimpleNamespace(close=lambda: closed.append(True))
    search_module = types.ModuleType("app.integrations.shared_concepts")
    search_module.SharedConceptsSearch = SimpleNamespace(from_env=lambda: search)
    translation_module = types.ModuleType("app.integrations.translation")
    translation_module.TranslationService = SimpleNamespace(
        from_env=lambda: SimpleNamespace(enabled=False)
    )
    monkeypatch.setitem(sys.modules, "app.integrations.shared_concepts", search_module)
    monkeypatch.setitem(sys.modules, "app.integrations.translation", translation_module)
    monkeypatch.setattr(b, "load_pairs", lambda *_: [])
    with pytest.raises(RuntimeError):
        b.main([])
    assert closed == [True]


def test_corrupt_russian_fixture_rejected(tmp_path):
    if not b.DEFAULT_GOLD.exists():
        pytest.skip("Закреплённый checkout RESEARCH отсутствует")
    translations = json.loads(b.RUSSIAN.read_text(encoding="utf-8"))
    translations["3A52-A01"] = "???"
    fixture = tmp_path / "russian.json"
    fixture.write_text(json.dumps(translations), encoding="utf-8")
    with pytest.raises(ValueError):
        b.load_pairs(b.DEFAULT_GOLD, fixture)


@pytest.mark.parametrize(("en_language", "ru_language"), [("ru", "ru"), ("en", "en")])
def test_wrong_detected_language_rejected(en_language, ru_language):
    class Translator:
        async def prepare(self, text):
            return SimpleNamespace(
                search_text=text, language=en_language if text == "english" else ru_language
            )

    class Search:
        async def search(self, text):
            return SimpleNamespace(paths=[], identity={"generation": "g"})

    pairs = [{"id": "1", "group": "A", "en": "english", "ru": "russian", "gold": {"a"}}]
    with pytest.raises(ValueError):
        asyncio.run(b.evaluate(pairs, Search(), Translator()))
