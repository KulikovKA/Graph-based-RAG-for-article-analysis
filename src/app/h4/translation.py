"""Клиент закрытого сервиса перевода для последовательного worker."""

import os
import re
from typing import Any

import httpx

from .c2 import technical

PORT = 18741
ROUTE = "/h4/translate"


def token() -> str:
    value = os.environ.get("H4_TOKEN", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", value):
        raise ValueError("Нужен H4_TOKEN")
    return value


def validate(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 8192:
        raise ValueError("Неверный запрос H4")


def accepted(text: str, finish: str) -> str:
    if finish not in ("stop", "length"):
        raise ValueError("Неверный протокол")
    error = technical({"raw_translation": text, "finish_reason": finish})
    if error:
        raise ValueError("C2: " + error)
    return text


def translate(
    text: str, language: str, *, docker: bool = True, degraded: bool = False, timeout: float = 120
) -> dict[str, Any]:
    validate(text)
    if not 0 < timeout <= 120:
        raise ValueError("Неверный timeout")
    if language == "en":
        return {"text": text, "profile": "EN_BYPASS"}
    if language != "ru":
        raise ValueError("Ожидается en или ru")
    host = "host.docker.internal" if docker else "127.0.0.1"
    profile = "A0_DEGRADED" if degraded else "A2"
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response = client.post(
            f"http://{host}:{PORT}{ROUTE}",
            json={"text": text, "profile": profile},
            headers={"Authorization": "Bearer " + token()},
        )
    if response.status_code == 422:
        raise ValueError("C2: перевод отклонён")
    response.raise_for_status()
    data: dict[str, Any] = response.json()
    if not isinstance(data, dict):
        raise ValueError("Неверный протокол H4")
    if data["profile"] != profile or data["layers"] != (0 if degraded else 33):
        raise RuntimeError("Неверный профиль перевода")
    accepted(data["text"], "stop")
    return data
