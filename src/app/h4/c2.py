"""Первый ответ Hy-MT3, COMP-RET-010C/011, RESEARCH 9ae7ec9."""

import re

PROMPT = "Translate the following segment into English, without additional explanation:\n\n"
GENERATION = dict(
    temperature=0,
    seed=20261203,
    max_tokens=512,
    repeat_penalty=1.05,
    top_p=0.6,
    top_k=20,
    n=1,
    cache_prompt=False,
)
SPECIAL = re.compile(r"<[|｜][^<>\n]+[|｜]>|</?think>|\[/?INST\]|</?s>")


def technical(attempt: dict[str, object]) -> str | None:
    text = attempt.get("raw_translation")
    if not isinstance(text, str) or not text.strip():
        return "EMPTY_OR_INVALID"
    if attempt.get("finish_reason") not in (None, "stop"):
        return "INCOMPLETE"
    if SPECIAL.search(text):
        return "SPECIAL_TOKENS"
    if re.match(r"(?i)\s*(?:```|(?:english )?translation\s*:)", text) or re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text
    ):
        return "INVALID_STRUCTURE"
    # Отдельные символы в формулах и идентификаторах не определяют язык ответа.
    words = re.findall(r"[^\W\d_]{2,}", text)
    if (
        len(words) >= 3
        and sum(bool(re.fullmatch(r"[А-Яа-яЁё]+", word)) for word in words) / len(words) > 0.6
    ):
        return "OFF_TARGET"
    return None
