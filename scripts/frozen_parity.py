"""Один синтетический вопрос по обоим профилям, без записи в хранилища."""

import json
from argparse import ArgumentParser
from pathlib import Path

from scv2_storage import stores

from app.frozen.parity import compare
from app.frozen.search import FrozenSearch
from app.h4.cpu import CPU


def main() -> None:
    parser = ArgumentParser()
    parser.add_argument(
        "--reference", type=Path, default=Path("tests/fixtures/frozen_corpus200.json")
    )
    args = parser.parse_args()
    reference = json.loads(args.reference.read_bytes())
    with stores() as storage:
        failures = compare(FrozenSearch(storage, CPU(), docker=False, initial_only=True), reference)
    if failures:
        raise SystemExit("FAIL: " + ", ".join(failures))
    print("PASS Hybrid + Hybrid Graph: channels, linking, BFS, paths, evidence, RRF")


if __name__ == "__main__":
    main()
