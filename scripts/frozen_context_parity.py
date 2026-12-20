"""V7. Девять закреплённых вопросов, один поиск на пару вопрос/профиль."""

import asyncio
import json
import os
import re
import secrets
import threading
from argparse import ArgumentParser
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from http.server import HTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from scv2_storage import stores

from app.frozen.index import GENERATION
from app.frozen.packing import WordPiece
from app.frozen.search import FrozenSearch
from app.h4.cpu import CPU
from app.h4.native import handler, llama
from app.h4.translation import PORT
from app.scv2.kernel import digest
from app.services.retrieval import CandidateRetrievalService

INPUTS = "4749e3d16c2e8f390f362804970e6a861e5b5770b969f6ed019b8b4b87f72fae"


def pilot() -> tuple[list[dict[str, str]], dict[str, tuple[str, str]]]:
    cases = json.loads(Path("tests/fixtures/frozen_pilot.json").read_bytes())
    doc = Path("docs/MAIN_INT_002.md").read_text(encoding="utf-8")
    oracle = {
        q: (a, b)
        for q, a, b in re.findall(r"\| (x-c200-[^ ]+) \| ([a-f0-9]{64}) \| ([a-f0-9]{64}) \|", doc)
    }
    if digest(cases) != INPUTS or len(oracle) != 9 or set(oracle) != {q["id"] for q in cases}:
        raise ValueError("Нарушена фиксация V7")
    return cases, oracle


class Pilot(FrozenSearch):
    """Только для приёмки. При различии перевода общий проход получает архивный EN."""

    case: dict[str, str]
    mt: dict[str, Any] | None
    translation_status: str

    def translation(self, question: str, language: str) -> dict[str, Any]:
        if language == "en":
            return super().translation(question, language)
        if question != self.case["ru"]:
            raise ValueError("Чужой запрос")
        if self.mt is None:
            self.translation_status = "FAIL"
            try:
                live = super().translation(question, language)
                if (
                    live["text"] == self.case["en"]
                    and live["profile"] == "A2"
                    and live["layers"] == 33
                    and live["buffer_mib"] > 0
                ):
                    self.translation_status = "PASS"
                    self.mt = live
            except Exception as exc:
                print("translation", type(exc).__name__, flush=True)
            if self.mt is None:
                self.mt = super().translation(self.case["en"], "en")
        return self.mt


@contextmanager
def native() -> Iterator[None]:
    secret = secrets.token_urlsafe(32)
    previous = os.environ.get("H4_TOKEN")
    os.environ["H4_TOKEN"] = secret
    try:
        with (
            llama() as (client, stats, _),
            HTTPServer(("127.0.0.1", PORT), handler(client, stats, secret)) as server,
        ):
            print(json.dumps(stats), flush=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield
            finally:
                server.shutdown()
                worker.join()
    finally:
        if previous is None:
            os.environ.pop("H4_TOKEN", None)
        else:
            os.environ["H4_TOKEN"] = previous


async def run(en_only: bool) -> None:
    cases, oracle = pilot()
    failed = False
    with stores() as storage:
        engine = Pilot(storage, CPU(), docker=False, initial_only=True)
        tokenizer = WordPiece(engine.cpu.tokenizer)
        owner, chat = uuid4(), uuid4()
        for case in cases:
            engine.case = case
            engine.translation_status = "NOT RUN"
            engine.mt = None
            for profile, expected in zip(
                ("hybrid", "hybrid_graph"), oracle[case["id"]], strict=True
            ):
                result: dict[str, Any] = dict(id=case["id"], profile=profile, en="FAIL")
                try:
                    output = await CandidateRetrievalService.search_frozen(
                        engine,
                        question=case["en" if en_only else "ru"],
                        language="en" if en_only else "ru",
                        profile=profile,
                        generation_id=UUID(GENERATION),
                        owner_id=owner,
                        conversation_id=chat,
                    )
                    meta = output.snapshot["frozen"]
                    refs = meta["references"]
                    tokens = tokenizer.count(output.text)
                    documents = [w["document_id"] for w in refs]
                    result.update(
                        tokens=tokens,
                        docs=len(documents),
                        sha=meta["context_sha256"],
                        evidence=len(output.evidence),
                    )
                    if (
                        meta["status"] == "ok"
                        and meta["profile"] == profile
                        and len(set(documents)) == len(documents) <= 20
                        and tokens == output.pack.token_count <= 8192
                        and digest(refs) == expected == meta["context_sha256"]
                    ):
                        result["en"] = "PASS"
                except Exception as exc:
                    result["error"] = type(exc).__name__
                    import traceback

                    result["where"] = [
                        f"{Path(e.filename).name}:{e.lineno}"
                        for e in traceback.extract_tb(exc.__traceback__)[-3:]
                    ]
                result["translation"] = engine.translation_status
                result["h4"] = (
                    "NOT RUN"
                    if en_only
                    else "PASS"
                    if result["en"] == engine.translation_status == "PASS"
                    else "FAIL"
                )
                print(json.dumps(result), flush=True)
                failed |= result["en"] != "PASS" or result["h4"] == "FAIL"
    if failed:
        raise SystemExit(1)


def main() -> None:
    parser = ArgumentParser()
    parser.add_argument("--en-only", action="store_true")
    args = parser.parse_args()
    with nullcontext() if args.en_only else native():
        asyncio.run(run(args.en_only))


if __name__ == "__main__":
    main()
