"""Ограниченное обновление SCV2 из публичного OpenAlex."""

import argparse
import asyncio
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from filelock import FileLock
from neo4j import GraphDatabase
from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL

from app.article_delta.pipeline import Abstract, ArticleDelta
from app.domain.external_ids import canonical_external_id
from app.domain.source import ScientificWork, SourceStatus
from app.integrations.openalex import OpenAlexClient
from app.scv2 import database as db
from app.scv2 import schema
from app.scv2.graph import GraphStore
from app.scv2.import_corpus200 import NAMESPACE
from app.scv2.kernel import digest
from app.scv2.publication import published
from app.scv2.storage import Storage
from app.scv2.vectors import VectorStore

LICENSES = {"cc0", "cc-by", "cc-by-sa"}
SAFE_FAILURES = {
    "invalid_scope",
    "openalex_unavailable",
    "cursor_cycle",
    "checkpoint_corrupted",
    "initial_import_required",
    "foreign_pending",
    "checkpoint_scope_changed",
    "publication_changed",
    "product_disabled",
}
MAX_PAGES = 3
PAGE_SIZE = 25


@dataclass(frozen=True)
class Scope:
    query: str
    ids: tuple[str, ...]
    limit: int
    start: str
    end: str

    def validate(self) -> None:
        start, end = datetime.fromisoformat(self.start), datetime.fromisoformat(self.end)
        if (
            start.tzinfo is None
            or end.tzinfo is None
            or start >= end
            or (end - start).total_seconds() > 86400 * 366
            or not 1 <= self.limit <= 5
            or bool(self.query.strip()) == bool(self.ids)
            or len(self.query) > 2000
            or len(self.ids) > 5
            or len(set(self.ids)) != len(self.ids)
            or any(canonical_external_id("openalex", i) != i for i in self.ids)
        ):
            raise ValueError("invalid_scope")


def abstract(work: ScientificWork) -> Abstract | None:
    if (
        work.source != "openalex"
        or work.language != "en"
        or work.work_type != "article"
        or not work.abstract
        or not work.title
        or not work.primary_location_is_oa
        or work.license not in LICENSES
    ):
        return None
    metadata = dict(
        publication_date=str(work.publication_date) if work.publication_date else None,
        updated_at=work.updated_at.isoformat() if work.updated_at else None,
        doi=work.doi,
        landing_page_url=work.landing_page_url,
        authors=[asdict(a) for a in work.authors],
        topics=[asdict(t) for t in work.topics],
        license_basis="OpenAlex primary_location",
        primary_location_is_oa=True,
    )
    return Abstract(
        canonical_external_id("openalex", work.external_id),
        work.title,
        work.abstract,
        work.source_url,
        work.license,
        "en",
        topic=work.topics[0].name or "" if work.topics else "",
        metadata=metadata,
    )


async def discover(
    client: OpenAlexClient, scope: Scope, known: dict[str, str]
) -> tuple[list[Abstract], dict[str, int]]:
    scope.validate()
    articles = []
    seen = dict(known)
    hashes = set(known.values())
    stats = dict(pages=0, discovered=0, duplicates=0, changed=0, ineligible=0, truncated=0)
    cursor = "*"
    visited = set()
    for i in range(len(scope.ids) if scope.ids else MAX_PAGES):
        if scope.ids:
            response = await client.fetch(scope.ids[i])
        else:
            filters = (
                f"language:en,type:article,from_publication_date:{scope.start[:10]},"
                f"to_publication_date:{scope.end[:10]}"
            )
            response = await client.search(
                scope.query, per_page=PAGE_SIZE, cursor=cursor, filters=filters
            )
        if response.status not in (SourceStatus.OK, SourceStatus.EMPTY):
            raise RuntimeError("openalex_unavailable")
        stats["pages"] += 1
        for work in response.works:
            stats["discovered"] += 1
            item = abstract(work)
            if item is None:
                stats["ineligible"] += 1
                continue
            doc = item.document()
            key, sha = doc["document_id"], doc["text_sha256"]
            if key in seen:
                stats["duplicates" if seen[key] == sha else "changed"] += 1
                continue
            seen[key] = sha
            if sha in hashes:
                stats["duplicates"] += 1
                continue
            hashes.add(sha)
            articles.append(item)
            if len(articles) == scope.limit:
                stats["truncated"] = int(not scope.ids or i + 1 < len(scope.ids))
                return articles, stats
        if not scope.ids:
            if not response.next_cursor:
                break
            if response.next_cursor in visited or response.next_cursor == cursor:
                raise ValueError("cursor_cycle")
            visited.add(cursor)
            cursor = response.next_cursor
            if i + 1 == MAX_PAGES:
                stats["truncated"] = 1
    return articles, stats


def save(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump({"payload": payload, "sha256": digest(payload)}, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def load(path: Path) -> dict[str, Any]:
    packet = json.loads(path.read_bytes())
    payload = packet["payload"]
    if not isinstance(payload, dict) or digest(payload) != packet["sha256"]:
        raise ValueError("checkpoint_corrupted")
    return payload


def recover(storage: Storage, checkpoint: dict[str, Any] | None) -> None:
    # Pending может принадлежать иному процессу. Сверяем источник и родителя.
    with storage.engine.connect() as conn:
        state = db.singleton(conn)
        if state is None or state["current_id"] is None:
            raise ValueError("initial_import_required")
        pending = state["pending_id"]
        if pending is None:
            return
        if checkpoint is None or checkpoint.get("result") is not None:
            raise ValueError("foreign_pending")
        ledger = (
            conn.execute(select(schema.ledger).where(schema.ledger.c.id == pending))
            .mappings()
            .one()
        )
        docs = dict(
            conn.execute(
                select(schema.chunk.c.source_document_id, schema.document.c.text_hash)
                .join(
                    schema.document,
                    schema.document.c.source_id == schema.chunk.c.source_document_id,
                )
                .where(schema.chunk.c.introduced_generation == pending)
            ).all()
        )
        expected = {a["document_id"]: db.text_hash(a["text"]) for a in checkpoint["articles"]}
        if (
            not docs
            or not docs.keys() <= expected.keys()
            or any(expected[k] != v for k, v in docs.items())
            or str(ledger["parent_id"]) != checkpoint["parent"]
        ):
            raise ValueError("foreign_pending")
    ArticleDelta(storage).resume(expected_pending=pending)


def execute(
    storage: Storage,
    job: ArticleDelta,
    client: OpenAlexClient,
    scope: Scope,
    run_id: str,
    root: Path,
) -> dict[str, Any]:
    scope.validate()
    root.mkdir(parents=True, exist_ok=True)
    path = root / (digest(run_id) + ".json")
    identity = digest(asdict(scope))
    with FileLock(str(root / "increment.lock"), timeout=0):
        cp = load(path) if path.exists() else None
        if cp and cp["scope"] != identity:
            raise ValueError("checkpoint_scope_changed")
        if cp and cp.get("result") is not None:
            result: dict[str, Any] = cp["result"]
            return result
        recover(storage, cp)
        if cp is None:
            with storage.reader() as (parent, session):
                published(session, parent)
                known = {
                    r["source_id"]: r["text_hash"] for r in db.all_rows(session, schema.document)
                }

            async def fetch() -> tuple[list[Abstract], dict[str, int]]:
                async with client.client:
                    return await discover(client, scope, known)

            articles, stats = asyncio.run(fetch())
            cp = dict(
                scope=identity,
                parent=str(parent),
                articles=[asdict(a) for a in articles],
                stats=stats,
            )
            save(path, cp)
        articles = [Abstract(**a) for a in cp["articles"]]
        # Повтор после успешной публикации обрабатывает тот же пакет как дубликаты.
        with storage.reader() as (parent, session):
            published(session, parent)
            if str(parent) != cp["parent"]:
                cp["parent"] = str(parent)
                save(path, cp)
        generation = job.append(articles, expected_parent=parent)
        with storage.reader() as (current, session):
            if current != generation:
                raise ValueError("publication_changed")
            published(session, current)
        result = dict(
            cp["stats"], stage="complete", revisions=len(articles), generation=str(generation)
        )
        save(path, dict(cp, result=result))
        return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()
    if os.getenv("PUBLIC_SCV2_ENABLED") != "1":
        raise RuntimeError("product_disabled")
    scope = Scope(
        os.getenv("PUBLIC_SCV2_QUERY", ""),
        tuple(os.getenv("PUBLIC_SCV2_IDS", "").split()),
        int(os.getenv("PUBLIC_SCV2_MAX_ARTICLES", "5")),
        args.start,
        args.end,
    )
    scope.validate()
    engine = create_engine(
        URL.create(
            "postgresql+psycopg",
            username=os.environ["PRODUCT_PG_USER"],
            password=os.environ["PRODUCT_PG_PASSWORD"],
            host="postgres",
            port=5432,
            database=os.environ["PRODUCT_PG_DB"],
        )
    )
    driver = GraphDatabase.driver(
        "bolt://neo4j-main:7687", auth=("neo4j", os.environ["SCV2_NEO4J_PASSWORD"])
    )
    vectors = VectorStore("http://qdrant:6333", os.getenv("SCV2_QDRANT_API_KEY"))
    storage = Storage(engine, GraphStore(driver, "neo4j", NAMESPACE), vectors)
    client = httpx.AsyncClient()
    try:
        result = execute(
            storage,
            ArticleDelta(storage),
            OpenAlexClient.from_environment(client),
            scope,
            args.run_id,
            Path("/opt/product-progress"),
        )
        print(json.dumps(result), flush=True)
    finally:
        vectors.client.close()
        driver.close()
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        code = str(exc)
        raise SystemExit(code if code in SAFE_FAILURES else "product_increment_failed") from None
