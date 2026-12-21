"""Ядро normalization для аннотаций из RESEARCH 9ae7ec9."""

import re
import unicodedata

from app.h4.ner import validate_span

NORMALIZER_VERSION = "spacy-en-nfc-v1"


def safe_unicode(value):
    return " ".join(unicodedata.normalize("NFC", value).split())


def _aligned_long_form(text, short, start, end):
    chars = [c for c in short if c.isalnum()]
    if not 2 <= len(chars) <= 10 or not any(c.isalpha() for c in chars):
        return None
    words = list(re.finditer(r"\S+", text[start:end]))
    limit = min(len(chars) + 5, len(chars) * 2)
    if not words:
        return None
    start += words[max(0, len(words) - limit)].start()
    j = end - 1
    for index in range(len(chars) - 1, -1, -1):
        while j >= start:
            if text[j].casefold() == chars[index].casefold() and (
                index != 0 or j == start or not text[j - 1].isalnum()
            ):
                break
            j -= 1
        if j < start:
            return None
        j -= 1
    begin = j + 1
    return begin, end


def detect_abbreviations(text):
    result = []
    for match in re.finditer(r"\(([^()\n]{2,120})\)", text):
        inner = match[1].strip()
        inner_start = match.start(1) + len(match[1]) - len(match[1].lstrip())
        boundary = max(text.rfind(c, 0, match.start()) for c in (".", ";", "!", "?", "\n")) + 1
        left_end = match.start()
        while left_end > boundary and text[left_end - 1].isspace():
            left_end -= 1
        short, short_start = inner, inner_start
        long_span = None
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,14}", inner):
            long_span = _aligned_long_form(text, short, max(boundary, left_end - 250), left_end)
        if long_span is None:
            preceding = re.search(r"[A-Za-z][A-Za-z0-9-]{1,14}$", text[boundary:left_end])
            if preceding:
                short = preceding[0]
                short_start = boundary + preceding.start()
                long_span = _aligned_long_form(text, short, inner_start, inner_start + len(inner))
        if long_span and any(c.isupper() for c in short):
            a, b = long_span
            if b - a <= len(short):
                continue
            result.append(
                {
                    "short_form": short,
                    "long_form": text[a:b],
                    "short_start": short_start,
                    "short_end": short_start + len(short),
                    "long_start": a,
                    "long_end": b,
                    "scope": "document_candidate_only",
                }
            )
    return sorted(result, key=lambda x: (x["short_start"], x["long_start"]))


class LinguisticNormalizer:
    def __init__(self):
        import spacy

        self.nlp = spacy.load("en_core_web_sm", exclude=["ner", "parser"])
        if "ner" in self.nlp.pipe_names:
            raise ValueError("spaCy NER must be disabled")

    def analyze(self, text):
        return self.nlp(text)

    def normalize(self, text, start, end, *, analyzed=None, abbreviations=None):
        surface = text[start:end]
        validate_span(text, start, end, surface)
        doc = self.analyze(text) if analyzed is None else analyzed
        if doc.text != text:
            raise ValueError("Linguistic analysis belongs to a different source")
        quoted_marks = set()
        for quoted in re.finditer(r"(?<!\w)(?:'[^'\n]+'|‘[^’\n]+’|’[^’\n]+’)(?!\w)", text):
            quoted_marks.update((quoted.start(), quoted.end() - 1))
        pieces, tokens = [], []
        cursor = start
        for token in doc:
            a, b = token.idx, token.idx + len(token.text)
            if b <= start or a >= end:
                continue
            a, b = max(start, a), min(end, b)
            raw = text[a:b]
            complete = a == token.idx and b == token.idx + len(token.text)
            possessive = complete and token.tag_ == "POS" and token.idx not in quoted_marks
            ordinary = (
                complete
                and raw.isascii()
                and raw.isalpha()
                and raw.islower()
                and token.pos_ != "PROPN"
            )
            lemma = token.lemma_ if ordinary and token.lemma_ else raw
            pieces.append(text[cursor:a])
            pieces.append("" if possessive else lemma)
            tokens.append(
                {
                    "text": raw,
                    "start": a,
                    "end": b,
                    "lemma": lemma,
                    "pos": token.pos_,
                    "tag": token.tag_,
                    "morph": token.morph.to_dict(),
                    "partial_token": not complete,
                    "possessive": possessive,
                }
            )
            cursor = b
        pieces.append(text[cursor:end])
        lemma = safe_unicode("".join(pieces))
        definitions = detect_abbreviations(text) if abbreviations is None else abbreviations
        candidates = [
            item
            for item in definitions
            if item["short_form"] == surface
            or (item["long_start"] == start and item["long_end"] == end)
        ]
        return {
            "surface_text": surface,
            "normalized_form": lemma or safe_unicode(surface),
            "lemma": lemma or safe_unicode(surface),
            "tokens": tokens,
            "abbreviation_candidates": candidates,
            "normalizer_version": NORMALIZER_VERSION,
        }


class ScientificNormalizer(LinguisticNormalizer):
    def normalize(self, text, start, end, *, analyzed=None, abbreviations=None):
        doc = self.analyze(text) if analyzed is None else analyzed
        base = super().normalize(text, start, end, analyzed=doc, abbreviations=[])
        tokens = base["tokens"]
        lexical = [t for t in tokens if any(c.isalnum() for c in t["text"])]
        head = lexical[-1] if lexical else None
        pieces, cursor, changes = [], start, []
        for t in tokens:
            a, b, raw = t["start"], t["end"], t["text"]
            replacement = raw
            attached = (a > start and not text[a - 1].isspace() and text[a - 1] not in "'‘\"") or (
                b < end and not text[b].isspace() and text[b] not in "'’\""
            )
            if t["possessive"]:
                replacement = ""
            elif (
                t is head
                and not t["partial_token"]
                and not attached
                and raw.isascii()
                and raw.isalpha()
                and raw.islower()
                and t["pos"] == "NOUN"
                and t["tag"] == "NNS"
                and t["morph"].get("Number") == "Plur"
                and t["lemma"].isascii()
                and t["lemma"].isalpha()
                and t["lemma"].islower()
            ):
                replacement = t["lemma"]
            pieces.extend((text[cursor:a], replacement))
            if replacement != raw:
                changes.append(
                    {
                        "start": a,
                        "end": b,
                        "original": raw,
                        "replacement": replacement,
                        "rule": "possessive_POS" if t["possessive"] else "plural_noun_head",
                    }
                )
            cursor = b
        pieces.append(text[cursor:end])
        form = safe_unicode("".join(pieces)) or safe_unicode(text[start:end])
        definitions = detect_abbreviations(text) if abbreviations is None else abbreviations
        candidates = [
            d
            for d in definitions
            if d["short_form"] == text[start:end]
            or (d["long_start"] == start and d["long_end"] == end)
        ]
        return {
            **base,
            "normalized_form": form,
            "lemma": form,
            "abbreviation_candidates": candidates,
            "changes": changes,
            "normalizer_version": "scientific-noun-head-nfc-v1",
        }
