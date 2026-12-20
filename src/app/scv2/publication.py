"""Проверка цепочки опубликованных поколений под Storage.reader()."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.storage.models import IndexGeneration

from . import database as db
from . import schema
from .kernel import digest
from .storage import generation_provenance


def published(session: Session, generation: UUID) -> tuple[dict[str, Any], frozenset[str]]:
    state = db.singleton(session)
    if not state or state["pending_id"] or generation != state["current_id"]:
        raise ValueError("Нет согласованной публикации SCV2")
    identity = state["identity"]
    provenance = generation_provenance(identity)
    lineage = {identity["source_generation"]}
    current = None
    key: UUID | None = generation
    while key is not None:
        if str(key) in lineage:
            raise ValueError("Цикл поколений")
        row = (
            session.execute(select(schema.ledger).where(schema.ledger.c.id == key)).mappings().one()
        )
        index = session.get(IndexGeneration, key)
        manifest = row["manifest"]
        parent = row["parent_id"]
        if (
            row["status"] != "verified"
            or index is None
            or index.parent_id != parent
            or index.config_versions_json.get("scv2") != manifest
            or any(manifest.get(k) != v for k, v in provenance.items())
            or db.stable_id("generation", row["request_hash"]) != key
        ):
            raise ValueError("Несогласованная цепочка поколений")
        if parent is None:
            if row["request_hash"] != digest(["initial", identity["source_hashes"]]):
                raise ValueError("Чужой исходный снимок")
        else:
            if (
                manifest.get("parent") != str(parent)
                or manifest.get("request_hash") != row["request_hash"]
            ):
                raise ValueError("Изменён manifest delta")
            lineage.add(str(key))
        if current is None:
            current = manifest
        key = parent
    if not current or not all(
        current.get(k) for k in ("math_digest", "corpus_digest", "graph_digest", "counts")
    ):
        raise ValueError("Неполный manifest")
    db.verify_publication(session, generation, current)
    return current, frozenset(lineage)
