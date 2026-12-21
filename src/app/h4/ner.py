"""Анализ запросов E3 из RESEARCH 9ae7ec9, query_analysis и ner_v2."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, TypedDict


def validate_span(text: str, start: int, end: int, surface: str) -> None:
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= len(text)
        or text[start:end] != surface
    ):
        raise ValueError("Offsets must be exact Unicode codepoint source spans")


def postprocess(
    text: str, raw_windows: list[tuple[int, list[dict[str, Any]]]], descriptions: dict[str, str]
) -> list[dict[str, Any]]:
    """Сохраняем пересечения и разные типы одного фрагмента."""
    mentions: dict[tuple[int, int, str], dict[str, Any]] = {}
    for offset, predictions in raw_windows:
        for item in predictions:
            a, b = offset + item["start"], offset + item["end"]
            validate_span(text, a, b, item["text"])
            if item["label"] not in descriptions:
                raise ValueError("Detector returned a label outside the frozen descriptions")
            hint = descriptions[item["label"]]
            if (
                isinstance(item["score"], bool)
                or not isinstance(item["score"], int | float)
                or not math.isfinite(item["score"])
                or not 0 <= item["score"] <= 1
            ):
                raise ValueError("Detector score must be finite and between zero and one")
            key = a, b, hint
            candidate = {
                "start": a,
                "end": b,
                "surface_text": item["text"],
                "ner_label_hint": hint,
                "score": float(item["score"]),
            }
            if key not in mentions or candidate["score"] > mentions[key]["score"]:
                mentions[key] = candidate
    return [mentions[key] for key in sorted(mentions)]


E3_DESCRIPTORS = {
    "OBJECT": "physical, biological or digital object",
    "ACTOR": "person or organization",
    "CONCEPT": "scientific concept or theory",
    "METHOD": "algorithm or research method",
    "PROCESS": "event or scientific process",
    "DATA_RESOURCE": "dataset or research corpus",
    "ATTRIBUTE": "property, parameter or metric",
    "RESULT": "measured or observed result",
    "CONDITION": "experimental or contextual condition",
    "TASK": "research task or application",
    "MECHANISM": "mechanism explaining a phenomenon",
}
MODEL_ID = "fastino/gliner2.5-base-v1@54785d51df8d86a0d8f2eb212fec15871aad2c4d"


class QueryMention(TypedDict):
    mention_id: str
    surface_text: str
    start: int
    end: int
    label: str
    score: float


class QueryAnalysis(TypedDict):
    text: str
    mentions: list[QueryMention]
    model_identifier: str
    threshold: float
    warnings: list[str]


class E3Extractor:
    def __init__(self, model_path: str | Path):
        self.model_path = Path(model_path)
        self._model: Any = None
        self._schema: Any = None

    def load(self) -> None:
        if self._model is None:
            import torch
            from gliner2 import AutoExtractor

            torch.set_num_threads(4)
            model = AutoExtractor.from_pretrained(
                str(self.model_path),
                map_location="cpu",
                local_files_only=True,
                attention_backend="standard",
            )
            model.to("cpu").float().eval()
            self._model = model
            self._schema = model.create_schema().entities(E3_DESCRIPTORS)

    def predict(self, text: str, threshold: float) -> list[dict[str, Any]]:
        self.load()
        if (
            len(self._model.processor.transform_record(text, self._schema, max_len=None).input_ids)
            > 512
        ):
            raise ValueError("Question exceeds the E3 prompt token budget")
        import torch

        with torch.inference_mode():
            result = self._model.extract_entities(
                text,
                E3_DESCRIPTORS,
                threshold=threshold,
                include_confidence=True,
                include_spans=True,
                overlap_policy="allow",
                max_len=None,
            )
        return [
            dict(
                start=p["start"],
                end=p["end"],
                text=p["text"],
                label=E3_DESCRIPTORS[label],
                score=p["confidence"],
            )
            for label, items in result["entities"].items()
            for p in items
        ]


class QueryAnalyzer:
    def __init__(self, extractor: E3Extractor) -> None:
        threshold = 0.15
        self.extractor = extractor
        self.threshold = float(threshold)

    def analyze(self, text: str) -> QueryAnalysis:
        if not isinstance(text, str):
            raise TypeError("Question must be a string")
        if not text.strip():
            return {
                "text": text,
                "mentions": [],
                "model_identifier": MODEL_ID,
                "threshold": self.threshold,
                "warnings": ["empty_question"],
            }
        raw = self.extractor.predict(text, self.threshold)
        processed = postprocess(text, [(0, raw)], {v: k for k, v in E3_DESCRIPTORS.items()})
        mentions: list[QueryMention] = []
        for item in processed:
            identity = f"{text}\0{item['start']}\0{item['end']}\0{item['ner_label_hint']}"
            mentions.append(
                {
                    "mention_id": "qm:" + hashlib.sha256(identity.encode("utf-8")).hexdigest(),
                    "surface_text": item["surface_text"],
                    "start": item["start"],
                    "end": item["end"],
                    "label": item["ner_label_hint"],
                    "score": item["score"],
                }
            )
        return {
            "text": text,
            "mentions": mentions,
            "model_identifier": MODEL_ID,
            "threshold": self.threshold,
            "warnings": [] if mentions else ["empty_ner"],
        }
