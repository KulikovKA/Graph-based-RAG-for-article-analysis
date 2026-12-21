"""Перенос contexts из RESEARCH 9ae7ec9 для FROZEN Corpus200."""

import re
from bisect import bisect_left, bisect_right
from typing import Any

from app.h4.ner import validate_span

WINDOW = "S1"
WINDOWS = dict(S0=0, S1=1, S2=2, S3=3, W8=8, W16=16, W32=32, W64=64, W128=128)
PREFIX = "query: "
MAX_TOKENS = 512
WORD = re.compile(r"\S+")
TERMINAL = re.compile(r"""[.!?]+[”’'"\])}]*(?=\s|$)""")
ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|cf|vs|approx|al|figs?|eqs?|refs?|nos?|dr|prof|mr|mrs|ms|"
    r"vol|pp|supp|viz)\.|\b(?:[A-Za-z]\.){2,}|\b[A-Z]\.)$",
    re.IGNORECASE,
)


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Сохраняет исходную пунктуацию и обходит точки в научных сокращениях."""
    start = 0
    spans = []
    for match in TERMINAL.finditer(text):
        end = match.end()
        following = re.search(r"\S", text[end:])
        if following and text[end + following.start()].islower():
            continue
        if match[0] == "." and following and ABBREVIATION.search(text[max(start, end - 24) : end]):
            continue
        if text[start:end].strip():
            first = start + len(text[start:end]) - len(text[start:end].lstrip())
            spans.append((first, end))
        start = end
    if text[start:].strip():
        spans.append((start + len(text[start:]) - len(text[start:].lstrip()), len(text.rstrip())))
    return spans


class DocumentWindows:
    def __init__(self, text: str) -> None:
        self.text = text
        words = [(m.start(), m.end()) for m in WORD.finditer(text)]
        self.bounds = {
            "S": tuple(zip(*sentence_spans(text), strict=False)),
            "W": tuple(zip(*words, strict=False)),
        }

    def window(self, name: str, start: int, end: int) -> tuple[int, int]:
        if not 0 <= start < end <= len(self.text) or not self.text[start:end].strip():
            raise ValueError("Invalid source mention span")
        starts, ends = self.bounds[name[0]]
        radius = WINDOWS[name]
        first = bisect_right(ends, start)
        last = bisect_left(starts, end) - 1
        return min(start, starts[max(0, first - radius)]), max(
            end, ends[min(len(ends) - 1, last + radius)]
        )


def fit_window(
    tokenizer: Any, text: str, name: str, left: int, right: int, start: int, end: int
) -> tuple[int, int]:
    head = PREFIX + name + ". "
    encoded = tokenizer.encode(head + text[left:right])
    if len(encoded.ids) <= MAX_TOKENS:
        return left, right
    mention_left, mention_right = len(head) + start - left, len(head) + end - left
    before = [b - len(head) + left for a, b in encoded.offsets if len(head) < b <= mention_left]
    after = [a - len(head) + left for a, b in encoded.offsets if mention_right <= a < b]
    budget = MAX_TOKENS - (len(encoded.ids) - len(before) - len(after))
    if budget < 0 and len(tokenizer.encode(head + text[start:end]).ids) > MAX_TOKENS:
        raise ValueError("Name and intact source mention exceed E5 token limit")
    budget = max(0, budget)
    take_left = min(len(before), max(budget // 2, budget - len(after)))
    take_right = min(len(after), budget - take_left)
    while True:
        new_left = before[len(before) - take_left - 1] if take_left < len(before) else left
        new_right = after[take_right] if take_right < len(after) else right
        if len(tokenizer.encode(head + text[new_left:new_right]).ids) <= MAX_TOKENS:
            return new_left, new_right
        if take_left >= take_right and take_left:
            take_left -= 1
        elif take_right:
            take_right -= 1
        else:
            if len(tokenizer.encode(head + text[start:end]).ids) > MAX_TOKENS:
                raise ValueError("Name and intact source mention exceed E5 token limit")
            return start, end


class QueryContexts:
    def __init__(self, tokenizer: Any) -> None:
        self.tokenizer = tokenizer

    def __call__(self, query: Any) -> list[str]:
        text = query["text"]
        windows = DocumentWindows(text)
        result = []
        for mention in query["mentions"]:
            name, start, end = (mention[key] for key in ("surface_text", "start", "end"))
            validate_span(text, start, end, name)
            left, right = windows.window(WINDOW, start, end)
            lo, hi = fit_window(self.tokenizer, text, name, left, right, start, end)
            result.append(f"{name}. {text[lo:hi]}")
        return result
