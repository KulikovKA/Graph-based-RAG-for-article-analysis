import asyncio
import logging
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from app.integrations.translation import (
    _PROTECTED,
    MarianTranslationProvider,
    TranslationError,
    TranslationService,
    detect_language,
)


class FakeProvider:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []

    async def translate(self, text, *, protected_retry):
        self.calls.append((text, protected_retry))
        value = next(self.outputs)
        if isinstance(value, Exception):
            raise value
        return value(text) if callable(value) else value


def run(coro):
    return asyncio.run(coro)


def test_english_exact_bypass_and_language():
    provider = FakeProvider([])
    service = TranslationService(provider)
    source = "  Search LiFePO4 and 20 mg  "
    result = run(service.prepare(source))
    assert (result.original, result.search_text, result.language) == (source, source, "en")
    assert provider.calls == []
    assert detect_language("Изучить LiFePO4") == "mixed"
    assert detect_language("изучить") == "ru"


def test_mixed_is_translated_whole_and_preserved():
    source = "Найти LiFePO4 и 20 mg"
    provider = FakeProvider(["Find LiFePO4 and 20 mg"])
    result = run(TranslationService(provider).prepare(source))
    assert (result.original, result.search_text, result.language) == (
        source,
        "Find LiFePO4 and 20 mg",
        "mixed",
    )
    assert provider.calls == [(source, False)]


@pytest.mark.parametrize(
    ("source", "bad", "good"),
    [
        ("Найти 20 mg", "Find 21 mg", "Find 20 mg"),
        ("Найти 20 mg", "Find 20 kg", "Find 20 mg"),
        ("Найти H2O", "Find H2", "Find H2O"),
        ("Найти E=mc2", "Find E=mc3", "Find E=mc2"),
        ("Найти NASA", "Find Nasa", "Find NASA"),
        ("Найти iPhone", "Find Phone", "Find iPhone"),
        ("Не искать 20", "Find 20", "Do not find 20"),
        ("Найти 20 и 20", "Find 20", "Find 20 and 20"),
    ],
)
def test_retry_if_protected_content_changed(source, bad, good):
    def protected_good(_text):
        result = good
        for index, match in enumerate(_PROTECTED.finditer(source)):
            result = result.replace(match.group(), f"ZXQ{index:04d}QXZ", 1)
        return result

    provider = FakeProvider([bad, protected_good])
    result = run(TranslationService(provider).prepare(source))
    assert result.search_text == good
    assert provider.calls[0] == (source, False)
    assert provider.calls[1][1] is True


def test_retry_failure_is_closed_and_message_safe():
    provider = FakeProvider(["Find 21", "Find 22"])
    with pytest.raises(TranslationError) as caught:
        run(TranslationService(provider).prepare("Найти 20"))
    assert caught.value.code == "TRANSLATION_VALIDATION_FAILED"
    assert "Переформулируйте" in str(caught.value)
    assert len(provider.calls) == 2


def test_ambiguous_units_and_negative_numbers():
    source = "В чём роль прибора с температурой -20 °C?"
    provider = FakeProvider(["What is the role of the device with temperature -20 °C?"])
    assert run(TranslationService(provider).prepare(source)).search_text.startswith("What")
    provider = FakeProvider(["What is the role of the device with temperature 20 °C?", "invalid"])
    with pytest.raises(TranslationError):
        run(TranslationService(provider).prepare(source))


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Почему не используют TiO2 при 25 °C?", "Why not use TiO2 at 25°C?"),
        ("Найти 25 °C", "Find 25\u00a0° C"),
        ("Найти 20 mg", "Find 20mg"),
        ("Найти E=mc2", "Find E = mc2"),
    ],
)
def test_equivalent_protected_spacing(source, translated):
    provider = FakeProvider([translated])
    assert run(TranslationService(provider).prepare(source)).search_text == translated
    assert len(provider.calls) == 1


@pytest.mark.parametrize("translated", ["Find −25 °C", "Find 26 °C", "Find 25 °F"])
def test_spacing_normalization_never_accepts_changed_measurement(translated):
    provider = FakeProvider([translated, "missing marker"])
    with pytest.raises(TranslationError) as caught:
        run(TranslationService(provider).prepare("Найти 25 °C"))
    assert caught.value.code == "TRANSLATION_VALIDATION_FAILED"


def test_retry_rejects_missing_or_duplicate_markers():
    for output in ("Find", "Find ZXQ0000QXZ and ZXQ0000QXZ"):
        provider = FakeProvider(["Find 21", output])
        with pytest.raises(TranslationError):
            run(TranslationService(provider).prepare("Найти 20"))


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Почему не используют TiO2 при 25 °C?", "Why isn't TiO2 used at 25 °C?"),
        ("Почему не используют TiO2 при 25 °C?", "Why isn’t TiO2 used at 25 °C?"),
        ("Почему не следует использовать TiO2?", "Why shouldn't TiO2 be used?"),
        ("Почему не применяют TiO2?", "Why can't TiO2 be used?"),
    ],
)
def test_english_contractions_preserve_negation(source, translated):
    provider = FakeProvider([translated])
    assert run(TranslationService(provider).prepare(source)).search_text == translated
    assert provider.calls == [(source, False)]


def test_lost_negation_still_rejected_after_retry():
    provider = FakeProvider(["Why is TiO2 used?", "Why is ZXQ0000QXZ used?"])
    with pytest.raises(TranslationError) as caught:
        run(TranslationService(provider).prepare("Почему не используют TiO2?"))
    assert caught.value.code == "TRANSLATION_VALIDATION_FAILED"
    assert len(provider.calls) == 2


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Найти CO₂ и H₂O", "Find CO₂ and H₂O"),
        ("Найти 5×10⁻³", "Find 5 × 10⁻³"),
        ("Найти 25 °С", "Find 25 °C"),
    ],
)
def test_unicode_formula_and_scientific_notation(source, translated):
    provider = FakeProvider([translated])
    assert run(TranslationService(provider).prepare(source)).search_text == translated


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Найти CO₂", "Find CO"),
        ("Найти CO₂", "Find O₂"),
        ("Найти H₂O", "Find H₂F"),
        ("Найти 5×10⁻³", "Find 5×10³"),
        ("Найти 5×10⁻³", "Find 5×10⁻⁴"),
    ],
)
def test_unicode_formula_changes_are_rejected(source, translated):
    provider = FakeProvider([translated, "missing marker"])
    with pytest.raises(TranslationError) as caught:
        run(TranslationService(provider).prepare(source))
    assert caught.value.code == "TRANSLATION_VALIDATION_FAILED"


def test_unavailable_disabled_and_limits(caplog):
    secret = "секретный запрос"
    provider = FakeProvider([RuntimeError(secret)])
    with caplog.at_level(logging.INFO):
        with pytest.raises(TranslationError) as caught:
            run(TranslationService(provider).prepare(secret))
    assert caught.value.code == "TRANSLATION_UNAVAILABLE"
    assert secret not in caplog.text
    assert secret not in str(caught.value)
    disabled = TranslationService()
    assert not disabled.enabled
    with pytest.raises(TranslationError) as caught:
        run(disabled.prepare(secret))
    assert caught.value.code == "TRANSLATION_DISABLED"
    for value in ("", " " * 2, "a" * 2001):
        with pytest.raises(TranslationError) as caught:
            run(disabled.prepare(value))
        assert caught.value.code == "TRANSLATION_VALIDATION_FAILED"


def test_configuration(monkeypatch):
    monkeypatch.delenv("TRANSLATION_PROVIDER", raising=False)
    assert TranslationService.from_env().identity == "disabled"
    monkeypatch.setenv("TRANSLATION_PROVIDER", "marian")
    monkeypatch.setenv("TRANSLATION_MODEL_PATH", "local-only")
    service = TranslationService.from_env()
    assert service.enabled and service.identity.startswith("marian-ru-en:")
    monkeypatch.setenv("TRANSLATION_BEAMS", "0")
    with pytest.raises(ValueError):
        TranslationService.from_env()


def test_lazy_load_local_cpu_and_serialization(monkeypatch):
    loads = []
    running = 0
    peak = 0
    gate = threading.Lock()

    class Tokenizer:
        eos_token_id = 2

        def __call__(self, text, **kwargs):
            return {"input_ids": SimpleNamespace(shape=(1, 3))}

        def decode(self, tokens, **kwargs):
            return "hello"

    class Model:
        def to(self, device):
            assert device == "cpu"

        def eval(self):
            pass

        def generate(self, **kwargs):
            nonlocal running, peak
            with gate:
                running += 1
                peak = max(peak, running)
            time.sleep(0.01)
            with gate:
                running -= 1
            return [[0, 2]]

    def load_tokenizer(path, **kwargs):
        loads.append(("tokenizer", path, kwargs))
        return Tokenizer()

    def load_model(path, **kwargs):
        loads.append(("model", path, kwargs))
        return Model()

    class InferenceMode:
        def __enter__(self):
            pass

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(
        sys.modules,
        "transformers",
        SimpleNamespace(
            AutoTokenizer=SimpleNamespace(from_pretrained=load_tokenizer),
            AutoModelForSeq2SeqLM=SimpleNamespace(from_pretrained=load_model),
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=InferenceMode))
    provider = MarianTranslationProvider("local", 20, 20, 4)
    assert loads == []

    async def invoke():
        return await asyncio.gather(
            *(provider.translate("текст", protected_retry=False) for _ in range(3))
        )

    assert run(invoke()) == ["hello"] * 3
    assert loads == [
        ("tokenizer", "local", {"local_files_only": True}),
        ("model", "local", {"local_files_only": True}),
    ]
    assert peak == 1
