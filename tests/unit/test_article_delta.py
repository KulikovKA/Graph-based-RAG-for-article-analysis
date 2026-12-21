"""Пороговые и контрактные проверки подготовки статьи, без моделей и БД."""

import re
from types import SimpleNamespace

import numpy as np
import pytest

from app.article_delta import inference as infer
from app.article_delta import relations, resolution
from app.article_delta.pipeline import Abstract, dense, recipe
from app.scv2.kernel import digest


def article(text="RNA uses ATP.", language="en"):
    return Abstract("W11", "Title", text, "https://example.test/11", "CC0", language).document()


def mention(doc, start, end, score):
    surface = doc["text"][start:end]
    return dict(
        document_id=doc["document_id"],
        revision_id=doc["revision_id"],
        source_reference=doc["source_reference"],
        start=start,
        end=end,
        score=score,
        normalized_form=surface,
        surface_text=surface,
        lemma=surface,
        ner_label_hint="OBJECT",
        tokens=[],
        abbreviation_candidates=[],
        model_identifier=recipe()["ner"]["model"],
        contract_version=infer.CONTRACT_VERSION,
        mention_id="m:"
        + relations.digest([doc["document_id"], doc["revision_id"], start, end, "OBJECT", "E3"]),
    )


def test_thresholds():
    doc = article()
    ner = dict(mentions=[mention(doc, 0, 3, 0.35), mention(doc, 9, 12, 0.46)], abbreviations=[])
    infer.validate_ner(doc, ner, recipe()["ner"])
    low = mention(doc, 0, 3, 0.349999)
    with pytest.raises(ValueError):
        infer.validate_ner(doc, dict(ner, mentions=[low]), recipe()["ner"])
    entities = infer.entities_for(doc, ner["mentions"])
    assert len(entities) == 2
    er = resolution.resolve_entities(
        {"W11": doc},
        {"W11": ner},
        {"W11": dict(entities=entities, relations=[])},
        recipe()["er"]["threshold"],
    )
    assert list(er["mapping"]) == [entities[1]["entity_id"]]
    (window,) = relations.make_windows(doc, entities, lambda _: True)
    raw = [dict(window=window, predictions=[dict(score=0.35)])]
    with pytest.raises(ValueError, match="threshold"):
        infer.validate_re(doc, dict(entities=entities, raw_windows=raw), ner, recipe()["re"])
    assert len(recipe()["re"]["ontology"]["relation_types"]) == 20


def test_local_abbreviation():
    doc = article("Ribonucleic acid (RNA) binds proteins.")
    definitions = infer.detect_abbreviations(doc["text"])
    (d,) = definitions
    ner = dict(
        mentions=[mention(doc, d[k + "_start"], d[k + "_end"], 0.85) for k in ("short", "long")],
        abbreviations=definitions,
    )
    entities = infer.entities_for(doc, ner["mentions"])
    er = resolution.resolve_entities(
        {"W11": doc}, {"W11": ner}, {"W11": dict(entities=entities, relations=[])}, 0.46
    )
    assert len(er["entities"]) == 1
    assert len(next(iter(er["entities"].values()))) == 2
    assert len(resolution.checked_entities({"W11": doc}, er)[0]["evidence"]) == 2


@pytest.mark.parametrize("text,lang", [("  ", "en"), ("hello", "ru"), ("", "en")])
def test_bad_input(text, lang):
    with pytest.raises(ValueError):
        article(text, lang)


def test_malformed_provenance():
    for url in ("https://", "file:///data", "https://user:pass@example.org/"):
        with pytest.raises(ValueError):
            Abstract("W1", "title", "text", url, "CC0", "en").document()


def test_offsets_and_s1():
    doc = article("β RNA")
    assert infer.e3_source_span(doc["text"], dict(text="RNA.", start=2, end=6)) == dict(
        text="RNA", start=2, end=5
    )
    with pytest.raises(ValueError):
        infer.e3_source_span(doc["text"], dict(text="RNA", start=1, end=4))
    a, b = np.eye(2, 384, dtype=np.float32)
    mean = resolution.mean_embeddings([a, b])
    assert mean.dtype == np.float64 and mean[0] == mean[1] == 0.5


class Tokens:
    def no_truncation(self):
        pass

    def no_padding(self):
        pass

    def to_str(self):
        return ""

    @classmethod
    def from_str(cls, text):
        return cls()

    def encode(self, text, **kw):
        return SimpleNamespace(offsets=[x.span() for x in re.finditer(r"\S+", text)])


def test_chunk_boundary():
    doc = article(" α " + "β " * 383 + "last ")
    models = SimpleNamespace(
        tokenizer=Tokens(), embed=lambda batch: np.ones((1, 384), dtype=np.float32)
    )
    (first, v), (last, _) = dense(models, doc)
    assert first["start"] == 1 and last["text"] == "last" and first["end"] + 1 == last["start"]
    assert last["id"] == digest(["W11", doc["text_sha256"], last["start"], last["end"]])
    assert v.dtype == np.float64 and np.isclose(np.linalg.norm(v), 1)
