"""Контракты H4 на синтетических данных. Сервисы моделей заменены."""

import json
import threading
import time
from http.server import HTTPServer
from types import SimpleNamespace

import httpx
import pytest

from app.h4 import models, native, translation
from app.h4.c2 import technical
from app.h4.cpu import CPU
from app.h4.ner import E3_DESCRIPTORS, QueryAnalyzer


@pytest.mark.parametrize(
    ("text", "finish", "reason"),
    [
        (" ", "stop", "EMPTY_OR_INVALID"),
        ("OK", "length", "INCOMPLETE"),
        ("<think>", "stop", "SPECIAL_TOKENS"),
        ("English translation: X", "stop", "INVALID_STRUCTURE"),
        ("a\x00b", "stop", "INVALID_STRUCTURE"),
        ("Это русский ответ", "stop", "OFF_TARGET"),
        ("one two три четыре пять", "stop", None),
        ("α = β", "stop", None),
    ],
)
def test_c2(text, finish, reason):
    assert technical(dict(raw_translation=text, finish_reason=finish)) == reason


def test_cpu_query(monkeypatch):
    def predict(text, threshold):
        assert text == "test" and threshold == 0.15
        return [
            dict(start=0, end=4, text=text, label=E3_DESCRIPTORS["TASK"], score=s)
            for s in (0.3, 0.7)
        ]

    cpu = CPU.__new__(CPU)
    cpu.ner = QueryAnalyzer(SimpleNamespace(predict=predict))
    monkeypatch.setattr(cpu, "embed", lambda texts: texts)
    monkeypatch.delenv("H4_TOKEN", raising=False)
    assert cpu.ner.analyze("")["warnings"] == ["empty_question"]
    result = cpu.prepare("test", "en")
    assert result["embedding"] == "test"
    (mention,) = result["query"]["mentions"]
    assert mention["score"] == 0.7 and mention["label"] == "TASK"
    for text, lang in [("", "en"), ("x", "fr"), ("a" * 8193, "ru")]:
        with pytest.raises(ValueError):
            cpu.prepare(text, lang)


def test_offload():
    buf = "Vulkan0 model buffer size = 10 MiB\n"
    log = "offloaded 33/33 layers to GPU"
    for invalid in [buf, log, buf + log.replace("33/", "32/"), buf.replace("10", "0") + log]:
        with pytest.raises(RuntimeError):
            native.evidence(invalid, "Vulkan0")
    assert native.evidence(buf + log, "Vulkan0")["layers"] == 33
    assert native.evidence("", None)["profile"] == "A0_DEGRADED"
    with pytest.raises(RuntimeError):
        native.evidence(log, None)


def test_files(tmp_path, monkeypatch):
    file = tmp_path / "model"
    file.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="SHA-256"):
        models.check(file, "0" * 64)
    monkeypatch.setattr(models, "version", lambda _: "0")
    with pytest.raises(RuntimeError):
        models.versions()
    monkeypatch.setenv("H4_SHARED", str(tmp_path))
    (tmp_path / "registry.json").write_text(json.dumps({"e5": {"directory": str(tmp_path)}}))
    with pytest.raises(ValueError, match="lock"):
        models.model("e5")


def test_gateway(monkeypatch):
    key = "a" * 40
    calls = []

    def post(path, json):
        assert path == "/v1/chat/completions"
        calls.append(json)
        if len(calls) == 2:
            return httpx.Response(
                200,
                request=httpx.Request("POST", "http://localhost"),
                json={"choices": [{"finish_reason": "length", "message": {"content": "invalid"}}]},
            )
        if len(calls) == 3:
            raise httpx.ConnectError("offline")
        if len(calls) == 4:
            time.sleep(0.15)
        return httpx.Response(
            200,
            request=httpx.Request("POST", "http://localhost"),
            json={"choices": [{"finish_reason": "stop", "message": {"content": "test"}}]},
        )

    handler = native.handler(SimpleNamespace(post=post), {"profile": "A2", "layers": 33}, key)
    with HTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setattr(translation, "PORT", server.server_port)
        monkeypatch.setenv("H4_TOKEN", key)
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
            ) as client:
                assert client.post(native.ROUTE).status_code == 401
                assert client.post("/v1/chat/completions").status_code == 404
                client.headers["Authorization"] = "Bearer " + key
                assert (
                    client.post(
                        native.ROUTE, json={"text": "x", "profile": "A2", "seed": 1}
                    ).status_code
                    == 400
                )
            with pytest.raises(httpx.HTTPStatusError):
                translation.translate("тест", "ru", docker=False, degraded=True)
            assert not calls
            assert translation.translate("тест", "ru", docker=False)["text"] == "test"
            assert calls[0] == dict(
                messages=[
                    {
                        "role": "user",
                        "content": "Translate the following segment into English, "
                        "without additional explanation:\n\nтест",
                    }
                ],
                temperature=0,
                seed=20261203,
                max_tokens=512,
                repeat_penalty=1.05,
                top_p=0.6,
                top_k=20,
                n=1,
                cache_prompt=False,
            )
            with pytest.raises(ValueError, match="C2"):
                translation.translate("тест", "ru", docker=False)
            with pytest.raises(httpx.HTTPStatusError) as err:
                translation.translate("тест", "ru", docker=False)
            assert err.value.response.status_code == 503
            with pytest.raises(httpx.ReadTimeout):
                translation.translate("тест", "ru", docker=False, timeout=0.05)
        finally:
            server.shutdown()
            thread.join()
    assert len(calls) == 4
