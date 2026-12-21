"""Проверка локальных адресов MAIN без Docker."""

from pathlib import Path
from runpy import run_path

import pytest


def test_storage_loopback(monkeypatch):
    urls = run_path(str(Path(__file__).resolve().parents[2] / "scripts/scv2_storage.py"))["urls"]
    monkeypatch.setitem(urls.__globals__, "docker", lambda *_: "article_analysis")
    for key in ("SCV2_QDRANT_URL", "SCV2_NEO4J_URI", "SCV2_SOURCE_NEO4J_URI"):
        monkeypatch.delenv(key, raising=False)

    def pg(address):
        return f"postgresql+psycopg://{address}/article_analysis"

    monkeypatch.setenv("SCV2_DATABASE_URL", pg("127.0.0.1:15432"))
    assert urls() == (
        pg("127.0.0.1:15432"),
        "http://127.0.0.1:6333",
        "bolt://127.0.0.1:27687",
        "bolt://127.0.0.1:17687",
    )
    for invalid in ("127.0.0.1:5432", "0.0.0.0:15432", "example.org:15432"):
        monkeypatch.setenv("SCV2_DATABASE_URL", pg(invalid))
        with pytest.raises(ValueError, match="15432"):
            urls()
