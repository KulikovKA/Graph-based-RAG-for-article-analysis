"""Проверка локального реестра без копирования и сетевого доступа."""

import hashlib
import json
import os
from importlib.metadata import version
from pathlib import Path

PINS = {
    "filelock": "4.2.4",
    "tqdm": "4.70.1",
    "psutil": "7.2.2",
    "numpy": "2.4.1",
    "torch": "2.11.0",
    "tokenizers": "0.22.2",
    "transformers": "5.1.0",
    "gliner2": "2.1.0",
    "onnxruntime": "1.31.0",
    "safetensors": "0.7.0",
    "huggingface-hub": "1.28.0",
}


def versions() -> dict[str, str]:
    actual = {name: version(name) for name in PINS}
    for key, expected in PINS.items():
        if actual[key].split("+")[0] != expected:
            raise RuntimeError(f"H4 требует {key} {expected}")
    return actual


def check(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256: {path.name}")


def model(name: str) -> Path:
    shared = Path(os.environ.get("H4_SHARED", Path.home() / "models/graph-rag-shared"))
    row = json.loads((shared / "registry.json").read_bytes())[name]
    lock = json.loads(Path("config/scv2_models.lock.json").read_bytes())[name]
    directory = Path(row.pop("directory"))
    if row != {k: v for k, v in lock.items() if k not in ("root", "subdir")}:
        raise ValueError(f"Реестр расходится с lock: {name}")
    if not directory.is_absolute() and os.name != "nt":
        directory = shared / name / row["revision"]
    directory = Path(os.environ.get("H4_" + name.upper(), directory))
    if not directory.is_absolute():
        raise ValueError("Нужен абсолютный путь к модели")
    for file, h in (row["pinned"] | row["auxiliary"]).items():
        check(directory / file, h)
    return directory / next(iter(row["pinned"])) if name in ("onnx", "hymt") else directory
