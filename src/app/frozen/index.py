"""Чтение неизменяемого индекса под общей блокировкой SCV2."""

from collections.abc import Iterator
from typing import Any

import numpy as np
from sqlalchemy import select

from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.import_corpus200 import (
    FINGERPRINT,
    HASHES,
    NAMESPACE,
    SOURCE_COMMIT,
    SOURCE_GENERATION,
)
from app.scv2.kernel import Entity, digest
from app.scv2.publication import published
from app.scv2.state import read_entity
from app.scv2.vectors import COLLECTIONS

from .bm25 import BM25

GENERATION = "d1532826-fa25-5510-9743-df36551097c9"


def projection(store: Any, role: str, count: int) -> None:
    name = COLLECTIONS[role]
    info = store.request("GET", f"/collections/{name}")
    spec = info["config"]["params"]["vectors"]
    specs = [spec] if role == "chunks" else [spec["name"], spec["context"]]
    if any(v["size"] != 384 or v["distance"] != "Dot" for v in specs):
        raise ValueError("Несовместимая проекция Qdrant")
    if info["points_count"] != count:
        raise ValueError("Размер проекции Qdrant расходится с PG")


class Corpus:
    def __init__(self, session: Any, store: Any) -> None:
        state = db.singleton(session)
        identity = state["identity"]
        self.manifest, self.lineage = published(session, state["current_id"])
        counts = self.manifest["counts"]
        self.entity_count = counts["RELEXEntity"]
        if (
            db.stored_corpus_digest(session, identity["dense_recipe"])
            != self.manifest["corpus_digest"]
        ):
            raise ValueError("Корпус не соответствует опубликованной generation")
        if (
            identity["source_commit"] != SOURCE_COMMIT
            or identity["source_generation"] != SOURCE_GENERATION
            or identity["source_hashes"] != HASHES
            or identity["graph_namespace"] != NAMESPACE
            or identity["graph_fingerprint"] != FINGERPRINT
        ):
            raise ValueError("Неверный источник Corpus200")
        self.docs = {row["source_id"]: dict(row) for row in db.all_rows(session, schema.document)}
        self.chunks = []
        vectors = []
        for i, row in enumerate(db.dense_rows(session)):
            did = row["source_document_id"]
            doc = self.docs[did]
            start, end = row["section_start"], row["section_end"]
            if (
                i != row["position"]
                or row["recipe_hash"] != identity["dense_recipe"]
                or row["hash"] != db.text_hash(row["text"])
                or end - start != len(row["text"])
                or row["source_id"] != digest([did, doc["text_hash"], start, end])
            ):
                raise ValueError("Нарушена привязка чанка")
            self.chunks.append(
                dict(
                    id=row["source_id"],
                    document_id=did,
                    start=start,
                    end=end,
                    text=row["text"],
                    text_sha256=doc["text_hash"],
                )
            )
            vectors.append(row["vector"])
        self.matrix = np.stack(vectors)
        if (
            len(self.docs) != counts["RELEXDocument"]
            or self.matrix.shape != (len(self.chunks), 384)
            or not np.allclose(np.linalg.norm(self.matrix, axis=1), 1, atol=1e-5)
        ):
            raise ValueError("Неверный индекс Corpus200")
        projection(store, "chunks", len(self.chunks))
        self.lexical = BM25(self.chunks)
        self.recipe = identity["recipe_hash"]

    def entities(self, session: Any, store: Any) -> Iterator[Entity]:
        projection(store, "entities", self.entity_count)
        rows = session.execute(select(schema.entity).execution_options(yield_per=100)).mappings()
        count = 0
        for row in rows:
            entity = read_entity(row)
            doc = self.docs[entity.document_id]
            if entity.recipe_hash != self.recipe or row["revision_id"] != doc["revision_id"]:
                raise ValueError("Неверная ревизия сущности")
            count += 1
            yield entity
        if count != self.entity_count:
            raise ValueError("Неполная проекция сущностей")

    def mapping(self, did: str) -> dict[str, Any]:
        doc = self.docs[did]
        return dict(
            document_id=str(doc["document_id"]),
            revision_id=str(doc["revision_id"]),
            source_revision=doc["source_revision"],
            text_sha256=doc["text_hash"],
        )
