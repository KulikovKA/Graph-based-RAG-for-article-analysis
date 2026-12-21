"""Упаковка, привязка свидетельств и изоляция без требуемого стенда."""

import re
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.frozen.index import GENERATION
from app.frozen.packing import pack, references
from app.integrations.redis_cache import RedisCache
from app.scv2.kernel import digest
from app.services.evidence_pack import EvidencePack
from app.services.frozen_context import FrozenContext, bind, cache_identity, pieces, text_hash
from app.services.memory_cache import ScopedStageCache


class Tokens:
    separate_counts = True

    def offsets(self, text):
        return [m.span() for m in re.finditer(r"\S+", text)]

    def count(self, text):
        return len(self.offsets(text))


def row(key, text):
    return dict(
        document_id=key,
        text=text,
        start=0,
        end=len(text),
        id="original",
        score=0.5,
        text_sha256=text_hash(text),
    )


def test_pack_unique_prefix_and_offsets():
    first = row("A", "β  γ   ")
    first["start"] = 37
    second = row("B", "😀  тест more")
    result = pack([first, first, second], Tokens(), budget=6)
    assert result["text"] == "[A] β  γ\n\n[B] 😀  тест"
    assert result["tokens"] == 6 and result["document_ids"] == ["A", "B"]
    refs = references(result["windows"])
    assert refs[0] == dict(document_id="A", text_sha256=first["text_sha256"], start=37, end=41)
    assert refs[1]["end"] == len("😀  тест")
    assert second["text"].endswith("more")
    assert not pack([], Tokens())["windows"]
    assert not pack([second], Tokens(), budget=1)["windows"]


def test_budget_and_top():
    assert len(pack([row(str(i), "word") for i in range(25)], Tokens())["windows"]) == 20
    packed = pack([row("A", "word " * 9000)], Tokens())
    assert packed["tokens"] == 8192
    assert packed["windows"][0]["end"] == 8191 * 5 - 1
    output = FrozenContext(packed["text"], EvidencePack((), 8192, 8192), {}, [], None)
    assert output.prompt("<", ">", len, len(output.text) + 2) == "<" + output.text + ">"
    with pytest.raises(ValueError, match="LLM"):
        output.prompt("<", ">", len, 8192)
    assert output.text == packed["text"]


def test_identity():
    scope = ScopedStageCache(RedisCache(None, scope_secret=b"t" * 32))
    result = dict(
        generation=GENERATION,
        requested="hybrid",
        profile="hybrid",
        status="ok",
        graph_failure=None,
        translation=dict(profile="EN_BYPASS", text="private"),
    )
    owner, chat = uuid4(), uuid4()

    def key(user=owner, conv=chat, **changes):
        return cache_identity(scope, user, conv, "private", "en", dict(result, **changes), False)

    assert "private" not in key()
    assert (
        len(
            {
                key(),
                key(uuid4()),
                key(conv=uuid4()),
                key(generation="new"),
                key(profile="hybrid_graph"),
                key(requested="hybrid_graph"),
                key(status="degraded"),
                key(translation=dict(profile="A2", text="private")),
            }
        )
        == 8
    )


def chunk(text, start, stop, rev):
    return SimpleNamespace(
        section_start=start,
        section_end=stop,
        hash=text_hash(text[start:stop]),
        text=text[start:stop],
        id=uuid4(),
        revision_id=rev,
        section="abstract",
        language="en",
    )


def test_cross_chunk_snapshot():
    text = "α beta gamma"
    doc = SimpleNamespace(
        id=uuid4(),
        external_id="W1",
        source="openalex",
        canonical_url="https://example.org",
        title="Article",
        kind="article",
        publication_date=None,
    )
    payload = dict(
        external_id="W1",
        canonical_url=doc.canonical_url,
        sections=[dict(name="abstract", text=text)],
    )
    rev = SimpleNamespace(id=uuid4(), normalized_json=payload, content_hash=digest(payload))
    chunks = [chunk(text, 0, 6, rev.id), chunk(text, 3, len(text), rev.id)]
    session = SimpleNamespace(execute=lambda stmt: [(rev, doc, c, "W1") for c in chunks])
    window = row("W1", text)
    packed = pack([window], Tokens())
    packed.update(
        references=references(packed["windows"]),
        context_sha256=digest(references(packed["windows"])),
    )
    mapping = dict(
        document_id=str(doc.id),
        revision_id=str(rev.id),
        source_revision="sha256:" + text_hash(text),
        text_sha256=text_hash(text),
    )
    result = dict(
        mapping={"W1": mapping},
        channels=dict(bm25=[window]),
        rrf=[window],
        trace={},
        requested="hybrid",
        profile="hybrid",
        translation={"profile": "EN_BYPASS"},
        status="ok",
        graph_failure=None,
    )
    out = bind(session, UUID(GENERATION), result, packed, None)
    assert len(out.snapshot["sources"]) == 1 and len(out.evidence) == 2
    assert "".join(item.quoted_span for item in out.pack.items) == text
    for part, c in zip(out.pack.items, chunks, strict=True):
        assert c.text[part.span_start : part.span_end] == part.quoted_span
    assert out.snapshot["frozen"]["references"] == packed["references"]
    mapping["source_revision"] = "foreign"
    with pytest.raises(ValueError, match="ревизии"):
        bind(session, UUID(GENERATION), result, packed, None)
    chunks[0].hash = "foreign"
    with pytest.raises(ValueError):
        pieces(window, text, chunks)
    with pytest.raises(ValueError):
        pieces(window, text, chunks[1:])


def test_service_keeps_lease_and_skips_legacy(monkeypatch):
    import asyncio
    from contextlib import contextmanager

    from app.services import frozen_context
    from app.services.retrieval import CandidateRetrievalService

    events = []

    @contextmanager
    def operation(question, language, profile, *, allow_hybrid, expected_generation):
        if str(expected_generation) != GENERATION:
            raise ValueError("Другое поколение")
        events.append("lease")
        try:
            yield (
                None,
                dict(
                    generation=GENERATION,
                    rrf=[],
                    channels={"bm25": [], "dense": []},
                    requested="hybrid",
                    profile="hybrid",
                    translation={"profile": "EN_BYPASS"},
                    status="ok",
                    graph_failure=None,
                ),
            )
        finally:
            events.append("release")

    engine = SimpleNamespace(operation=operation, cpu=SimpleNamespace(tokenizer=None))
    monkeypatch.setattr(frozen_context, "WordPiece", lambda _: Tokens())
    original = frozen_context.bind

    def mapping(*args):
        events.append("bind")
        return original(SimpleNamespace(execute=lambda _: []), *args[1:])

    monkeypatch.setattr(frozen_context, "bind", mapping)

    async def call(generation):
        return await CandidateRetrievalService.search_frozen(
            engine,
            question="test",
            language="en",
            profile="hybrid",
            generation_id=generation,
            owner_id=uuid4(),
            conversation_id=uuid4(),
        )

    with pytest.raises(ValueError):
        asyncio.run(call(uuid4()))
    assert not events
    empty = asyncio.run(call(UUID(GENERATION)))
    assert empty.text == "" and not empty.evidence
    assert [channel.status for channel in empty.coverage().channels] == ["empty", "empty"]
    assert events == ["lease", "bind", "release"]


def test_pilot_rejects_mismatched_translation(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path("scripts").resolve()))
    from frozen_context_parity import Pilot, pilot

    from app.frozen.search import FrozenSearch

    cases, oracle = pilot()
    assert len(cases) == len(oracle) == 9
    runner = Pilot(None, None)
    runner.case = cases[0]
    runner.mt = None

    def wrong(self, question, language):
        return {"text": "other" if language == "ru" else question, "profile": "EN_BYPASS"}

    monkeypatch.setattr(FrozenSearch, "translation", wrong)
    mt = runner.translation(runner.case["ru"], "ru")
    assert mt["text"] == runner.case["en"] and runner.translation_status == "FAIL"
