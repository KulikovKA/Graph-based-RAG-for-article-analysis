"""Локальная подготовка новых английских аннотаций и публикация в staging."""

import hashlib
import json
from dataclasses import dataclass, field
from functools import cached_property
from importlib.metadata import version
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import numpy as np

from app.frozen.kernels.contexts import DocumentWindows
from app.frozen.packing import WordPiece
from app.h4.models import model
from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.kernel import Entity, digest
from app.scv2.publication import published
from app.scv2.storage import Storage

from . import inference, resolution
from .relations import PREDICATES

ENTITY_RECIPE = "3f9c338ec2467bb46c3b83c6c12a8cabb58b0526c5862eaed3f4e7122967a89e"
DENSE_RECIPE = "72a02770fb12873c79153abc7ebc2457c01dd274148ba4117e0d4b088dac95b9"
BUILD = "ff824e707609275f28e9fd8a33ac360ff074f1bd1add8d536dc5d1b23a3cb3bb"


def recipe() -> dict[str, Any]:
    raw = Path(__file__).with_name("recipe.json").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != BUILD:
        raise ValueError("Изменена конфигурация извлечения")
    config: dict[str, Any] = json.loads(raw)
    if list(config["re"]["predicates"].items()) != list(PREDICATES.items()):
        raise ValueError("Изменён порядок предикатов")
    return config


@dataclass(frozen=True)
class Abstract:
    document_id: str
    title: str
    text: str
    source_url: str
    license: str
    language: str
    topic: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def document(self) -> dict[str, Any]:
        url = urlsplit(self.source_url)
        if (
            self.language != "en"
            or not self.text.strip()
            or not self.title.strip()
            or not self.license.strip()
            or url.scheme != "https"
            or not url.hostname
            or url.username is not None
        ):
            raise ValueError("Нужна разрешённая английская аннотация с источником")
        sha = db.text_hash(self.text)
        doc = dict(
            document_id=self.document_id,
            title=self.title,
            text=self.text,
            language=self.language,
            topic=self.topic,
            revision_id="sha256:" + sha,
            text_sha256=sha,
            source_url=self.source_url,
            license=self.license,
            source_reference=dict(
                provider="OpenAlex",
                source_url=self.source_url,
                section="abstract",
                license=self.license,
                text_sha256=sha,
                build=BUILD,
                openalex=self.metadata,
            ),
        )
        db.normalized(doc, DENSE_RECIPE)
        return doc


class Models:
    """Один набор моделей в выделенном последовательном процессе ingestion."""

    def __init__(self) -> None:
        from tokenizers import Tokenizer

        for package, pin in {
            "spacy": "3.8.18",
            "en-core-web-sm": "3.8.0",
            "torch": "2.11.0",
            "transformers": "5.1.0",
            "tokenizers": "0.22.2",
            "numpy": "2.4.1",
            "gliner": "0.2.26",
            "gliner2": "2.1.0",
            "peft": "0.21.2",
        }.items():
            if version(package).split("+")[0] != pin:
                raise RuntimeError(f"Требуется {package} {pin}")
        cfg = recipe()
        paths = {"ner": str(model("gliner")), "re": str(model("relex"))}
        root = model("e5")
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.ner = inference.ner_worker(cfg, paths)
        self.relations = inference.re_worker(cfg, paths)
        self.embed = inference.e5_worker(
            root, cfg["threads"], cfg["seed"], dict(token_limit=512, prefix="query: ")
        )


def vectors(
    models: Any, profiles: list[dict[str, Any]], documents: dict[str, Any], recipe_hash: str
) -> list[Entity]:
    tokenizer = models.tokenizer
    geometry = {key: DocumentWindows(doc["text"]) for key, doc in documents.items()}
    windows, _ = resolution.extract_windows(profiles, documents, geometry, tokenizer, "S1")
    names = [p["name"] for p in profiles]
    inputs = dict.fromkeys(chain(names, (c["input"] for row in windows for c in row["contexts"])))
    ordered = sorted(inputs, key=lambda value: len(tokenizer.encode("query: " + value).ids))
    if ordered and len(tokenizer.encode("query: " + ordered[-1]).ids) > 512:
        raise ValueError("Имя или окно S1 превышает лимит E5")
    values: dict[str, np.ndarray[Any, Any]] = {}
    for i in range(0, len(ordered), 8):
        batch = ordered[i : i + 8]
        array = np.asarray(models.embed(batch), dtype="<f4")
        if array.shape != (len(batch), 384) or not np.allclose(
            np.linalg.norm(array, axis=1), 1, rtol=0, atol=2e-6
        ):
            raise ValueError("Некорректный результат E5")
        values.update(zip(batch, array, strict=True))
    return [
        Entity.create(
            p,
            row["contexts"],
            (
                values[p["name"]],
                resolution.mean_embeddings([values[c["input"]] for c in row["contexts"]]),
            ),
            recipe_hash,
        )
        for p, row in zip(profiles, windows, strict=True)
    ]


def dense(models: Any, doc: dict[str, Any]) -> list[Any]:
    offsets = WordPiece(models.tokenizer).offsets(doc["text"])
    if not offsets:
        raise ValueError("Пустая токенизация аннотации")
    chunks = []
    for i in range(0, len(offsets), 384):
        start, end = offsets[i][0], offsets[min(i + 384, len(offsets)) - 1][1]
        text = doc["text"][start:end]
        key = digest([doc["document_id"], doc["text_sha256"], start, end])
        row = dict(
            id=key,
            document_id=doc["document_id"],
            text_sha256=doc["text_sha256"],
            start=start,
            end=end,
            text=text,
        )
        chunks.append((row, resolution.normalized(models.embed([text]))[0]))
    return chunks


def prepare(
    documents: list[dict[str, Any]], models: Any, identity: dict[str, Any]
) -> tuple[Any, ...]:
    cfg = recipe()
    docs = {doc["document_id"]: doc for doc in documents}
    ner, relations = {}, {}
    for key, doc in docs.items():
        ner[key] = models.ner(doc, None)
        inference.validate_ner(doc, ner[key], cfg["ner"])
        relations[key] = models.relations(doc, ner[key])
        inference.validate_re(doc, relations[key], ner[key], cfg["re"])
    resolved = resolution.resolve_entities(docs, ner, relations, cfg["er"]["threshold"])
    profiles = resolution.enrich_profiles(
        resolution.checked_entities(docs, resolved), docs, resolved
    )
    entities = vectors(models, profiles, docs, identity["recipe_hash"])
    chunks = [row for doc in documents for row in dense(models, doc)]
    nodes, edges = resolution.build_payload(identity, docs, resolved)
    return documents, chunks, entities, nodes, edges


class ArticleDelta:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    @cached_property
    def models(self) -> Models:
        return Models()

    def append(self, articles: list[Abstract], *, expected_parent: UUID | None = None) -> UUID:
        with self.storage.reader() as (current, session):
            if expected_parent is not None and current != expected_parent:
                raise RuntimeError("Родительское поколение изменилось")
            identity = db.singleton(session)["identity"]
            published(session, current)
            if identity["config"] != {
                "ec": {"name": 0.91, "context": 0.87},
                "cc": {"name": 0.93, "context": 0.90},
                "delta": "1/20",
            }:
                raise ValueError("Неутверждённая конфигурация SCV2")
            if identity["recipe_hash"] != ENTITY_RECIPE or identity["dense_recipe"] != DENSE_RECIPE:
                raise ValueError("Несовместимый recipe E5")
            known = {r["source_id"]: r["text_hash"] for r in db.all_rows(session, schema.document)}
            hashes = set(known.values())
            documents = []
            for article in articles:
                doc = article.document()
                key, sha = doc["document_id"], doc["text_sha256"]
                if key in known and known[key] != sha:
                    raise ValueError("Изменение ревизии запрещено")
                known[key] = sha
                if sha not in hashes:
                    hashes.add(sha)
                    documents.append(doc)
            if not documents:
                if not isinstance(current, UUID):
                    raise ValueError("Нет исходной generation")
                return current
        published_id: UUID = self.storage.append(
            *prepare(documents, self.models, identity), expected_parent=current
        )

        return published_id

    def resume(self, *, expected_pending: UUID | None = None) -> UUID | None:
        restored: UUID | None = self.storage.resume(expected_pending=expected_pending)
        return restored
