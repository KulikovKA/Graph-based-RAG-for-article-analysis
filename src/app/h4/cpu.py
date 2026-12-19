"""CPU-часть H4. Один экземпляр на последовательный worker."""

from functools import cached_property
from typing import Any

from .models import model, versions
from .ner import E3Extractor, QueryAnalyzer


def pool(hidden: Any, attention_mask: Any) -> Any:
    import numpy as np

    mask = attention_mask.astype(np.float32)[..., None]
    mean = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
    result = np.ascontiguousarray(
        mean / np.linalg.norm(mean, axis=1, keepdims=True), dtype=np.float32
    ).astype(np.float64)
    result /= np.linalg.norm(result, axis=1, keepdims=True)
    if result.shape != (len(hidden), 384) or not np.isfinite(result).all():
        raise ValueError("Некорректный E5")
    return result


class CPU:
    def __init__(self) -> None:
        import os

        os.environ["HF_HUB_OFFLINE"] = "1"
        self.versions = versions()
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.root = model("e5")
        self.tokenizer = Tokenizer.from_file(str(self.root / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=512)
        if self.tokenizer.token_to_id("[PAD]") != 0:
            raise ValueError("E5 PAD")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 8
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(
            str(model("onnx")), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.session.disable_fallback()
        if self.session.get_providers() != ["CPUExecutionProvider"]:
            raise RuntimeError("Неверный EP")

    @cached_property
    def ner(self) -> QueryAnalyzer:
        """Hybrid не открывает веса E3. Графовый профиль загружает их один раз."""
        extractor = E3Extractor(model("gliner"))
        extractor.load()
        self.device = str(next(extractor._model.parameters()).device)
        if self.device != "cpu":
            raise RuntimeError("GLiNER требует CPU")
        return QueryAnalyzer(extractor)

    def prepare(
        self, text: str, language: str, *, docker: bool = True, degraded: bool = False
    ) -> dict[str, Any]:
        from .translation import translate

        mt = translate(text, language, docker=docker, degraded=degraded)
        return {
            "translation": mt,
            "query": self.ner.analyze(mt["text"]),
            "embedding": self.embed([mt["text"]])[0],
        }

    def inputs(self, texts: list[str]) -> dict[str, Any]:
        import numpy as np

        rows = self.tokenizer.encode_batch(["query: " + text for text in texts])
        length = max(len(row.ids) for row in rows)
        inputs = {
            key: np.zeros((len(rows), length), dtype=np.int64)
            for key in ("input_ids", "attention_mask", "token_type_ids")
        }
        for i, row in enumerate(rows):
            for key, values in zip(
                inputs, (row.ids, row.attention_mask, row.type_ids), strict=True
            ):
                inputs[key][i, : len(values)] = values
        return inputs

    def embed(self, texts: list[str]) -> Any:
        inputs = self.inputs(texts)
        (hidden,) = self.session.run(None, inputs)
        return pool(hidden, inputs["attention_mask"])
