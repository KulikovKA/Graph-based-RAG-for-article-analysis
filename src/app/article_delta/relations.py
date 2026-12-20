"""Ядро relations для аннотаций из RESEARCH 9ae7ec9."""

import hashlib
import json
import math
import re

WORDS = re.compile(r"\w+(?:[-_]\w+)*|\S")

PREDICATES = {
    "IS_A": "is a",
    "HAS_PART": "has part",
    "HAS_MEMBER": "has member",
    "HAS_ATTRIBUTE": "has attribute",
    "HAS_RESULT": "has result",
    "USES": "uses",
    "USED_FOR": "used for",
    "APPLIED_TO": "applied to",
    "PERFORMS": "performs",
    "PRODUCES": "produces",
    "DERIVED_FROM": "derived from",
    "EVALUATED_ON": "evaluated on",
    "MEASURES": "measures",
    "CHANGES": "changes",
    "CAUSES": "causes",
    "DEPENDS_ON": "depends on",
    "EXPLAINS": "explains",
    "ASSOCIATED_WITH": "associated with",
    "COMPARED_WITH": "compared with",
    "LOCATED_IN": "located in",
}

TYPE_HINTS = {
    "HAS_ATTRIBUTE": (None, {"ATTRIBUTE"}),
    "HAS_RESULT": (None, {"RESULT"}),
    "USED_FOR": (None, {"TASK", "PROCESS"}),
    "PERFORMS": ({"ACTOR"}, {"PROCESS", "TASK"}),
    "EVALUATED_ON": (None, {"DATA_RESOURCE", "TASK"}),
    "MEASURES": (None, {"ATTRIBUTE"}),
    "EXPLAINS": ({"MECHANISM", "CONCEPT"}, {"PROCESS", "RESULT", "CONCEPT"}),
}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def make_windows(document, entities, fits, overlap=0.25):
    text = document["text"]
    boundaries = sorted({0, len(text)} | {m.start() for m in WORDS.finditer(text)})
    boundaries = [b for b in boundaries if not any(e["start"] < b < e["end"] for e in entities)]
    windows, left = [], 0
    while left < len(boundaries) - 1:
        low, high, best = left + 1, len(boundaries) - 1, None
        while low <= high:
            middle = (low + high) // 2
            if fits(text[boundaries[left] : boundaries[middle]]):
                best, low = middle, middle + 1
            else:
                high = middle - 1
        if best is None:
            raise ValueError("An indivisible E3 span exceeds the common token budget")
        start, end = boundaries[left], boundaries[best]
        members = [e["entity_id"] for e in entities if start <= e["start"] and e["end"] <= end]
        windows.append(
            {
                "window_id": "w:" + digest([document["document_id"], start, end]),
                "document_id": document["document_id"],
                "start": start,
                "end": end,
                "text": text[start:end],
                "entity_ids": members,
            }
        )
        if best == len(boundaries) - 1:
            break
        target = end - int((end - start) * overlap)
        candidates = [i for i in range(left + 1, best + 1) if boundaries[i] <= target]
        left = candidates[-1] if candidates else left + 1
    covered = {eid for window in windows for eid in window["entity_ids"]}
    if covered != {e["entity_id"] for e in entities}:
        raise ValueError("Window plan lost original entities")
    return windows


def plan_windows(documents, entities, paths, ontology, token_limit, overlap):
    from transformers import AutoTokenizer

    tokenizers, prompts, budgets = [], [], []
    labels = [code.lower().replace("_", " ") for code in ontology["entity_types"]]
    for path in paths.values():
        config = json.loads((path / "gliner_config.json").read_text(encoding="utf-8"))
        if config["words_splitter_type"] != "whitespace" or config["span_mode"] not in {
            "token_level",
            "markerV0",
        }:
            raise ValueError(
                "This adapter supports the downloaded token_level/markerV0 RelEx models"
            )
        tokenizer = AutoTokenizer.from_pretrained(str(path), local_files_only=True, use_fast=False)
        prompt = []
        for label in labels:
            prompt += [config["ent_token"], label]
        prompt.append(config["sep_token"])
        for label in PREDICATES.values():
            prompt += [config["rel_token"], label]
        prompt.append(config["sep_token"])
        budgets.append(
            min(token_limit, config["max_len"], config["encoder_config"]["max_position_embeddings"])
        )
        tokenizers.append(tokenizer)
        prompts.append(prompt)

    def fits(text):
        words = WORDS.findall(text)
        return all(
            len(t(p + words, is_split_into_words=True, truncation=False)["input_ids"]) <= b
            for t, p, b in zip(tokenizers, prompts, budgets, strict=False)
        )

    windows = []
    for document in documents:
        members = [e for e in entities if e["document_id"] == document["document_id"]]
        windows.extend(make_windows(document, members, fits, overlap))
    return windows, labels, min(budgets)


def explicit_span_embeddings(marker, words, indices):
    import torch

    starts = marker.project_start(words)[:, indices[:, 0], :]
    ends = marker.project_end(words)[:, indices[:, 1], :]
    return marker.out_project(torch.cat((starts, ends), dim=-1).relu())


def predict_window(
    model, window, members, labels, relation_threshold, token_limit, relation_labels=None
):
    import torch

    predicates = PREDICATES if relation_labels is None else relation_labels
    if not predicates or any(
        not isinstance(k, str) or not k or not isinstance(v, str) or not v.strip()
        for k, v in predicates.items()
    ):
        raise ValueError("Relation labels must contain nonempty string codes and prompts")
    if len(set(predicates.values())) != len(predicates):
        raise ValueError("Relation prompt text must be unique")
    if len(members) < 2:
        return [], {"tokens": 0, "spans": len(members), "pairs": 0}
    tokens, starts, ends = model.prepare_inputs([window["text"]])
    start_map, end_map = (
        {v: i for i, v in enumerate(starts[0])},
        {v: i for i, v in enumerate(ends[0])},
    )
    indices = []
    for entity in members:
        a, b = entity["start"] - window["start"], entity["end"] - window["start"]
        if a not in start_map or b not in end_map:
            raise ValueError(f"E3 span not aligned to GLiNER words: {entity['entity_id']}")
        indices.append([start_map[a], end_map[b]])  # Inclusive WORD end, exclusive CHAR end.
    collator = model.data_collator_class(
        model.config,
        data_processor=model.data_processor,
        return_tokens=True,
        return_entities=True,
        return_id_to_classes=True,
        return_rel_id_to_classes=True,
        prepare_labels=False,
    )
    batch = collator(
        model.prepare_base_input(tokens),
        entity_types=labels,
        relation_types=list(predicates.values()),
    )
    if batch["input_ids"].shape[1] > token_limit:
        raise ValueError("Actual collator token budget exceeds common window plan")
    from gliner.modeling.utils import build_all_entity_pairs, extract_prompt_features

    network = model.model
    if model.config.relations_layer != "none" or not hasattr(network, "pair_rep_layer"):
        raise ValueError("Expected v1.0 all-pairs relation head")
    with torch.inference_mode():
        encoded = network.token_rep_layer(batch["input_ids"], batch["attention_mask"])
        _, _, words, word_mask = network._extract_prompt_features_and_word_embeddings(
            encoded,
            batch["input_ids"],
            batch["attention_mask"],
            batch["text_lengths"],
            batch["words_mask"],
        )
        if hasattr(network, "rnn"):
            words = network.rnn(words, word_mask)
        if words.shape[1] != len(tokens[0]):
            raise RuntimeError("Word embeddings were truncated")
        supplied_indices = torch.tensor(indices, dtype=torch.long)
        representations = explicit_span_embeddings(
            network.span_rep_layer.span_rep_layer, words, supplied_indices
        )
        span_mask = torch.ones((1, len(indices)), dtype=torch.bool)
        pair_indices, pair_mask, heads, tails = build_all_entity_pairs(representations, span_mask)
        rel_prompts, _ = extract_prompt_features(
            model.config.rel_token_index,
            encoded,
            batch["input_ids"],
            batch["attention_mask"],
            1,
            representations.shape[-1],
            model.config.embed_rel_token,
        )
        if rel_prompts.shape[1] != len(predicates):
            raise RuntimeError("Relation prompt labels were truncated")
        pairs = network.pair_rep_layer(torch.cat((heads, tails), dim=-1))
        probabilities = torch.einsum("BND,BCD->BNC", pairs, rel_prompts)[0].sigmoid()
    selected = ((probabilities > relation_threshold) & pair_mask[0].bool().unsqueeze(-1)).nonzero()
    mapping = batch["rel_id_to_classes"]
    mapping = mapping[0] if isinstance(mapping, list) else mapping
    if [mapping[i + 1] for i in range(len(predicates))] != list(predicates.values()):
        raise RuntimeError("Relation prompt index-to-label mapping differs from supplied labels")
    raw = []
    for pair, label in selected.tolist():
        head, tail = pair_indices[0, pair].tolist()
        raw.append(
            {
                "head": {
                    "start": members[head]["start"] - window["start"],
                    "end": members[head]["end"] - window["start"],
                    "text": members[head]["surface_text"],
                },
                "tail": {
                    "start": members[tail]["start"] - window["start"],
                    "end": members[tail]["end"] - window["start"],
                    "text": members[tail]["surface_text"],
                },
                "relation": mapping[label + 1],
                "score": probabilities[pair, label].item(),
            }
        )
    audit = {
        "tokens": batch["input_ids"].shape[1],
        "spans": len(indices),
        "pairs": int(pair_mask.sum()),
        "supplied_word_spans": indices,
    }
    if relation_labels is not None:
        audit.update(
            relation_prompt_count=rel_prompts.shape[1],
            relation_codes=list(predicates),
            relation_prompts=[mapping[i + 1] for i in range(len(predicates))],
        )
    return raw, audit


def convert_prediction(raw, window, entities):
    lookup = {
        (e["start"], e["end"]): e for e in entities if e["document_id"] == window["document_id"]
    }
    endpoints = []
    for name in ("head", "tail"):
        part = raw[name]
        start, end = part["start"] + window["start"], part["end"] + window["start"]
        if not window["start"] <= start < end <= window["end"]:
            raise ValueError("Relation endpoint outside source window")
        entity = lookup.get((start, end))
        if entity is None or part["text"] != entity["surface_text"]:
            raise ValueError("Relation endpoint is not an exact supplied entity span")
        endpoints.append(entity)
    reverse = {label: code for code, label in PREDICATES.items()}
    if (
        raw["relation"] not in reverse
        or not math.isfinite(raw["score"])
        or not 0 <= raw["score"] <= 1
    ):
        raise ValueError("Invalid relation label/confidence")
    code = reverse[raw["relation"]]
    head, tail = endpoints
    hints = TYPE_HINTS.get(code)
    suspicious = bool(
        hints
        and any(
            expected is not None and not expected.intersection(entity["entity_types"])
            for expected, entity in zip(hints, endpoints, strict=False)
        )
    )
    return {
        "triple_id": "t:"
        + digest([window["document_id"], head["entity_id"], code, tail["entity_id"]]),
        "document_id": window["document_id"],
        "head_id": head["entity_id"],
        "tail_id": tail["entity_id"],
        "head_types": head["entity_types"],
        "tail_types": tail["entity_types"],
        "relation_type": code,
        "confidence": raw["score"],
        "suspicious_type_hint": suspicious,
        "evidence": [window],
    }


def deduplicate(relations):
    unique = {}
    for row in relations:
        key = row["triple_id"]
        if key not in unique:
            unique[key] = {**row, "evidence": list(row["evidence"])}
        else:
            unique[key]["confidence"] = max(unique[key]["confidence"], row["confidence"])
            existing = {w["window_id"] for w in unique[key]["evidence"]}
            unique[key]["evidence"].extend(
                w for w in row["evidence"] if w["window_id"] not in existing
            )
    return [unique[k] for k in sorted(unique)]


def mapped_relations(raw_windows, entities):
    return deduplicate(
        [
            convert_prediction(raw, result["window"], entities)
            for result in raw_windows
            for raw in result["predictions"]
        ]
    )
