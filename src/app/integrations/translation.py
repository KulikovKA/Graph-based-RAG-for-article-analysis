from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

Language = Literal["en", "ru", "mixed"]
logger = logging.getLogger(__name__)
_MAX_CHARS = 2000


@dataclass(frozen=True)
class QueryTranslation:
    original: str
    search_text: str
    language: Language


class TranslationError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__("Не удалось подготовить перевод для поиска. Переформулируйте запрос.")


class TranslationProvider(Protocol):
    async def translate(self, text: str, *, protected_retry: bool) -> str: ...


def detect_language(text: str) -> Language:
    russian = bool(re.search(r"[А-Яа-яЁё]", text))
    english = bool(re.search(r"[A-Za-z]", text))
    if russian and english:
        return "mixed"
    return "ru" if russian else "en"


# Сравнение кратности исключает потерю или подмену защищённых фрагментов.
_NUMBER = r"[+−-]?(?:\d+(?:[.,]\d+)?)(?:[eE][+−-]?\d+)?"
_UNIT = (
    r"(?:kg|mg|g|km|cm|mm|nm|μm|µm|m|ms|Hz|kHz|MHz|GHz|"
    r"kW|W|V|A|Pa|kPa|MPa|bar|mol|мг|кг|г|км|мм|см|мкм|нм|м|с|мс|Гц|кГц|"
    r"МГц|ГГц|Вт|кВт|В|А|Па|кПа|МПа|моль|%|°\s*[CС])"
)
_PROTECTED = re.compile(
    rf"(?<!\w)(?:[A-Za-zΑ-ω][\w]*(?:\s*[=+*/^]\s*[\w.+−-]+)+"
    rf"|[+−-]?(?:\d+(?:[.,]\d+)?)\s*[×x]\s*10[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
    rf"|[A-Za-z][A-Za-z₀₁₂₃₄₅₆₇₈₉]*[₀₁₂₃₄₅₆₇₈₉][A-Za-z₀₁₂₃₄₅₆₇₈₉]*"
    rf"|{_NUMBER}\s*{_UNIT}(?!\w)|[A-Za-zА-Яа-яЁё]+\d[\w.-]*"
    rf"|{_NUMBER}(?!\w)|[A-ZА-ЯЁ]{{2,}}[A-Za-zА-Яа-яЁё0-9-]*"
    rf"|[A-Za-z]+[A-Z][A-Za-z0-9]*)(?!\w)"
)
_NEG_RU = re.compile(r"(?<!\w)(?:не|нет|без|ни|никогда|никакой|никаких)(?!\w)", re.I)
_NEG_EN = re.compile(
    r"(?:(?<!\w)(?:no|not|never|without|neither|nor|none|cannot)|(?<=[A-Za-z])n['’]t)(?!\w)",
    re.I,
)


def _valid(source: str, translated: str) -> bool:
    if not isinstance(translated, str) or not translated.strip() or len(translated) > _MAX_CHARS:
        return False
    def normalize(item: str) -> str:
        return re.sub(r"\s+", "", item).replace("°С", "°C")

    source_fragments = Counter(normalize(item) for item in _PROTECTED.findall(source))
    translated_fragments = Counter(
        normalize(item) for item in _PROTECTED.findall(translated)
    )
    if source_fragments != translated_fragments:
        return False
    if re.search(r"[А-Яа-яЁё]", _PROTECTED.sub("", translated)):
        return False
    negations = len(_NEG_RU.findall(source)) + len(_NEG_EN.findall(source))
    result_negations = len(_NEG_RU.findall(translated)) + len(_NEG_EN.findall(translated))
    return negations == result_negations


class MarianTranslationProvider:
    def __init__(self, path: str, max_input_tokens: int, max_new_tokens: int, beams: int) -> None:
        self.path = path
        self.max_input_tokens = max_input_tokens
        self.max_new_tokens = max_new_tokens
        self.beams = beams
        self._lock = threading.Lock()
        self._model: Any = None
        self._tokenizer: Any = None

    async def translate(self, text: str, *, protected_retry: bool) -> str:
        return await asyncio.to_thread(self._translate_sync, text, protected_retry)

    def _translate_sync(self, text: str, protected_retry: bool) -> str:
        with self._lock:
            if self._model is None or self._tokenizer is None:
                from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

                tokenizer = AutoTokenizer.from_pretrained(self.path, local_files_only=True)
                model = AutoModelForSeq2SeqLM.from_pretrained(self.path, local_files_only=True)
                model.to("cpu")
                model.eval()
                self._tokenizer = tokenizer
                self._model = model
            import torch

            encoded = self._tokenizer(text, return_tensors="pt", truncation=False)
            if encoded["input_ids"].shape[-1] > self.max_input_tokens:
                raise TranslationError("TRANSLATION_VALIDATION_FAILED")
            with torch.inference_mode():
                result = self._model.generate(
                    **encoded,
                    max_new_tokens=self.max_new_tokens,
                    num_beams=1 if protected_retry else self.beams,
                    do_sample=False,
                )
            eos = self._tokenizer.eos_token_id
            if eos is not None and int(result[0][-1]) != eos:
                raise TranslationError("TRANSLATION_VALIDATION_FAILED")
            return str(self._tokenizer.decode(result[0], skip_special_tokens=True))


class TranslationService:
    def __init__(
        self, provider: TranslationProvider | None = None, *, identity: str = "disabled"
    ) -> None:
        self._provider = provider
        self.identity = identity
        self.enabled = provider is not None

    @classmethod
    def from_env(cls) -> TranslationService:
        name = os.getenv("TRANSLATION_PROVIDER", "disabled").strip().lower()
        if name == "disabled":
            return cls()
        if name != "marian":
            raise ValueError("Неизвестный TRANSLATION_PROVIDER")
        path = os.getenv("TRANSLATION_MODEL_PATH", "")
        try:
            input_tokens = int(os.getenv("TRANSLATION_MAX_INPUT_TOKENS", "512"))
            new_tokens = int(os.getenv("TRANSLATION_MAX_NEW_TOKENS", "512"))
            beams = int(os.getenv("TRANSLATION_BEAMS", "4"))
        except ValueError:
            raise ValueError("Неверные параметры переводчика") from None
        if min(input_tokens, new_tokens, beams) < 1 or not path.strip():
            raise ValueError("Неверные параметры переводчика")
        digest = hashlib.sha256(str(Path(path).resolve()).encode("utf-8"))
        for filename in ("config.json", "pytorch_model.bin", "model.safetensors"):
            try:
                stat = (Path(path) / filename).stat()
            except OSError:
                digest.update(f"{filename}:missing".encode())
            else:
                digest.update(f"{filename}:{stat.st_size}:{stat.st_mtime_ns}".encode())
        identity = f"marian-ru-en:{digest.hexdigest()}:{input_tokens}:{new_tokens}:{beams}:v2"
        return cls(
            MarianTranslationProvider(path, input_tokens, new_tokens, beams), identity=identity
        )

    async def prepare(self, text: str) -> QueryTranslation:
        started = time.monotonic()
        status = "success"
        code = "none"
        validation_status = "not_required"
        try:
            if not isinstance(text, str) or not text.strip() or len(text) > _MAX_CHARS:
                raise TranslationError("TRANSLATION_VALIDATION_FAILED")
            language = detect_language(text)
            if language == "en":
                return QueryTranslation(text, text, language)
            if self._provider is None:
                raise TranslationError("TRANSLATION_DISABLED")
            validation_status = "failed"
            for retry in (False, True):
                protected: dict[str, str] = {}
                request = text
                if retry:

                    def mask(match: re.Match[str], mapping: dict[str, str] = protected) -> str:
                        marker = f"ZXQ{len(mapping):04d}QXZ"
                        mapping[marker] = match.group()
                        return marker

                    if re.search(r"ZXQ\d{4}QXZ", text):
                        raise TranslationError("TRANSLATION_VALIDATION_FAILED")
                    request = _PROTECTED.sub(mask, text)
                try:
                    result = await self._provider.translate(request, protected_retry=retry)
                except TranslationError as exc:
                    if exc.code == "TRANSLATION_VALIDATION_FAILED" and not retry:
                        continue
                    raise
                except Exception:
                    raise TranslationError("TRANSLATION_UNAVAILABLE") from None
                if retry and isinstance(result, str):
                    markers = re.findall(r"ZXQ\d{4}QXZ", result)
                    if Counter(markers) != Counter(protected.keys()):
                        continue
                    for marker, original in protected.items():
                        result = result.replace(marker, original)
                if _valid(text, result):
                    validation_status = "passed"
                    return QueryTranslation(text, result, language)
            raise TranslationError("TRANSLATION_VALIDATION_FAILED")
        except TranslationError as exc:
            status, code = "error", exc.code
            raise
        finally:
            logger.info(
                "translation status=%s validation=%s code=%s latency_ms=%.1f",
                status,
                validation_status,
                code,
                (time.monotonic() - started) * 1000,
            )
