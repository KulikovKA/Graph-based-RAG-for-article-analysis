"""EE guard functions from pinned RESEARCH."""
import re
import numpy as np

RULES = ("result_type", "incompatible_types", "conflicting_expansions")
FLEXIBLE_TYPES = {"TASK", "PROCESS", "ATTRIBUTE", "CONCEPT"}
FUNCTION_WORDS = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}
def guard_reasons(a, b):
    lt, rt = set(a["entity_types"]), set(b["entity_types"])
    reasons = []
    if "RESULT" in lt | rt:
        reasons.append(RULES[0])
    if not lt & rt and not lt | rt <= FLEXIBLE_TYPES:
        reasons.append(RULES[1])
    expansions_a, expansions_b = a["expansions"], b["expansions"]
    for short in expansions_a.keys() & expansions_b.keys():
        # Общие содержательные слова оставляют вариант раскрытия открытым.
        first = set(re.findall(r"\w+", " ".join(expansions_a[short]))) - FUNCTION_WORDS
        second = set(re.findall(r"\w+", " ".join(expansions_b[short]))) - FUNCTION_WORDS
        if first and second and first.isdisjoint(second):
            reasons.append(RULES[2])
            break
    return reasons


def pair_guard_codes(entities, left, right, mask):
    # Типы векторизуются по небольшому числу наблюдаемых комбинаций меток.
    categories = sorted({tuple(e["entity_types"]) for e in entities})
    lookup = {key: i for i, key in enumerate(categories)}
    types = np.array([lookup[tuple(e["entity_types"])] for e in entities])
    table = np.zeros((len(categories), len(categories)), dtype=np.uint8)
    for i, a in enumerate(categories):
        for j, b in enumerate(categories):
            reasons = guard_reasons(dict(entity_types=a, expansions={}), dict(entity_types=b, expansions={}))
            table[i, j] = sum(1 << RULES.index(rule) for rule in reasons)
    li, ri = left[mask], right[mask]
    codes = table[types[li], types[ri]]
    has = np.array([bool(e["expansions"]) for e in entities])
    for k in np.flatnonzero(has[li] & has[ri]):
        if RULES[2] in guard_reasons(entities[li[k]], entities[ri[k]]):
            codes[k] |= 1 << 2
    return codes
