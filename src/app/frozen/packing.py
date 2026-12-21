"""COMP-RET-012. Упаковка из comparison/adapters.py (0743a4d)."""

from typing import Any

from app.scv2.kernel import digest


class WordPiece:
    separate_counts = True

    def __init__(self, tokenizer: Any) -> None:
        self.tokenizer = type(tokenizer).from_str(tokenizer.to_str())
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()

    def offsets(self, text: str) -> list[tuple[int, int]]:
        return [
            (a, b)
            for a, b in self.tokenizer.encode(text, add_special_tokens=False).offsets
            if b > a
        ]

    def count(self, text: str) -> int:
        return len(self.offsets(text))


def references(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: row[k] for k in ("document_id", "text_sha256", "start", "end")} for row in rows]


def context(result: dict[str, Any], tokenizer: WordPiece) -> dict[str, Any]:
    rows = result["rrf"][:20]
    packed = pack(rows, tokenizer)
    refs = references(packed["windows"])
    if packed["tokens"] > 8192:
        raise ValueError("Превышен бюджет E5")
    return dict(packed, references=refs, context_sha256=digest(refs))


def pack(
    candidates: list[dict[str, Any]], tokenizer: Any, budget: int = 8192, top_k: int = 20
) -> dict[str, Any]:
    windows: list[dict[str, Any]] = []
    seen: set[str] = set()
    text = ""
    packed_tokens = 0
    for row in candidates:
        if row["document_id"] in seen:
            continue
        if len(seen) == top_k:
            break
        piece = dict(row)
        prefix = ("\n\n" if text else "") + f"[{row['document_id']}] "
        separate = tokenizer.separate_counts and not any(
            char.isspace() for char in row["document_id"]
        )
        available = budget - packed_tokens - tokenizer.count(prefix) if separate else budget
        if separate and available < 0:
            continue
        offsets = tokenizer.offsets(row["text"])
        while offsets:
            fragment = row["text"][: offsets[-1][1]]
            fragment_tokens = tokenizer.count(fragment if separate else text + prefix + fragment)
            if fragment_tokens <= available:
                break
            offsets.pop()
        if not offsets:
            continue
        piece["text"] = fragment
        piece["end"] = row["start"] + len(piece["text"])
        windows.append(piece)
        text += prefix + piece["text"]
        packed_tokens = budget - available + fragment_tokens if separate else fragment_tokens
        seen.add(row["document_id"])
    return dict(
        document_ids=[row["document_id"] for row in windows],
        windows=windows,
        text=text,
        tokens=tokenizer.count(text),
    )
