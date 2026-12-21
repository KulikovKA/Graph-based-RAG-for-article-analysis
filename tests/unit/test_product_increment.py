"""Проверка адаптера OpenAlex и durable checkpoint на fixtures."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.article_delta.offline import Scope, abstract, discover, load, save
from app.integrations.openalex import OpenAlexClient, parse_work
from app.scv2.database import text_hash


def work(i, **changes):
    source = json.loads(Path("tests/fixtures/openalex/work_with_abstract.json").read_bytes())
    source.update(
        id=f"https://openalex.org/W{i}",
        type="article", primary_location={"is_oa": True, "license": "cc-by"}
    )
    source.update(changes)
    return source


def scope(ids=(), query="graph", limit=5):
    return Scope(query, ids, limit, "2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00")


def test_openalex_metadata():
    item = abstract(parse_work(work(20)))
    assert item.document_id == "W20" and item.license == "cc-by"
    assert (
        item.document()["source_reference"]["openalex"]["license_basis"]
        == "OpenAlex primary_location"
    )
    assert abstract(parse_work(work(20, language="ru"))) is None
    assert abstract(parse_work(work(20, primary_location={"is_oa": True}))) is None
    assert abstract(parse_work(work(20, abstract_inverted_index=None))) is None


def test_bounded_discovery():
    rows = [
        work(1),
        work(2),
        work(3, abstract_inverted_index={"Different": [0], "abstract": [1]}),
        work(4, language="ru"),
        work(5, abstract_inverted_index={"New": [0], "abstract": [1]}),
    ]
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"results": rows, "meta": {"next_cursor": None}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await discover(
                OpenAlexClient(client),
                scope(),
                {"W1": text_hash("Graph retrieval supports research.")},
            )

    articles, stats = asyncio.run(run())
    assert [a.document_id for a in articles] == ["W3", "W5"]
    assert stats["duplicates"] == 2 and stats["ineligible"] == 1
    assert len(calls) == 1 and calls[0].url.params["per_page"] == "25"


def test_empty_and_limit():
    async def run(rows):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"results": rows, "meta": {"next_cursor": None}})
            )
        ) as client:
            return await discover(OpenAlexClient(client), scope(limit=2), {})

    assert asyncio.run(run([]))[0] == []
    selected, stats = asyncio.run(
        run([work(i, abstract_inverted_index={f"Text{i}": [0]}) for i in range(8)])
    )
    assert len(selected) == 2 and stats["truncated"] == 1


def test_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    payload = {"articles": [], "parent": "initial"}
    save(path, payload)
    assert load(path) == payload
    path.write_text(path.read_text().replace("initial", "changed"))
    with pytest.raises(ValueError, match="checkpoint_corrupted"):
        load(path)


@pytest.mark.parametrize(
    "value", [scope(limit=6), scope(ids=("W1",)), scope(ids=("https://evil.test",), query="")]
)
def test_bad_scope(value):
    with pytest.raises(ValueError):
        value.validate()
