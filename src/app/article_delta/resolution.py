"""Ядро resolution для аннотаций из RESEARCH 9ae7ec9."""

import unicodedata
from collections import Counter, defaultdict
from typing import NamedTuple

import numpy as np

from app.frozen.kernels.contexts import fit_window
from app.h4.ner import validate_span
from app.scv2.graph import class_form
from app.scv2.graph import properties as graph_properties

CONTEXT_RADIUS = 120


class Profile(NamedTuple):
    entity_id: str
    document_id: str
    name: str
    entity_types: tuple[str, ...]
    aliases: tuple[str, ...]
    evidence: tuple[dict, ...]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def damaged(text):
    return "\ufffd" in text or any(
        unicodedata.category(c) == "Cc" and not c.isspace() for c in text
    )


def member_record(entity, document, resolution):
    flags = []
    text = document.get("text")
    start, end = entity["start"], entity["end"]
    valid_range = (
        isinstance(text, str)
        and isinstance(start, int)
        and isinstance(end, int)
        and 0 <= start < end <= len(text)
    )
    context = None
    if valid_range:
        left, right = max(0, start - CONTEXT_RADIUS), min(len(text), end + CONTEXT_RADIUS)
        context = dict(
            document_id=entity["document_id"],
            source_entity_id=entity["entity_id"],
            start=left,
            end=right,
            text=text[left:right],
            mention_start=start - left,
            mention_end=end - left,
        )
        if text[start:end] != entity["surface_text"]:
            flags.append("source_span_text_mismatch")
        if damaged(context["text"]):
            flags.append("damaged_context")
    else:
        flags.append("missing_context")
        flags.append(
            "invalid_source_offsets" if isinstance(text, str) and text else "missing_document_text"
        )
    if damaged(entity["surface_text"]):
        flags.append("damaged_name")
    types = entity["entity_types"]
    if len(types) > 1:
        flags.append("multiple_original_types")
    if not types:
        flags.append("missing_original_type")
    if {m["ner_label_hint"] for m in entity["source_mentions"]} != set(types):
        flags.append("source_mention_type_set_mismatch")
    if any(
        t.get("partial_token", False)
        for m in entity["source_mentions"]
        for t in m.get("tokens", [])
    ):
        flags.append("original_partial_token")
    if any(m.get("revision_id") != document.get("revision_id") for m in entity["source_mentions"]):
        flags.append("mention_document_revision_mismatch")
    return dict(
        source_entity=entity,
        source_mention_ids=[m["mention_id"] for m in entity["source_mentions"]],
        context=context,
        text_name=entity["surface_text"],
        text_name_context=f"Entity: {entity['surface_text']}\nContext: {context['text']}"
        if context
        else None,
        resolution_1b=resolution,
        quality_flags=sorted(set(flags)),
    )


def resolve_entities(documents, ner, re, threshold):
    sources = [e for doc in documents for e in re[doc]["entities"]]
    relations = [r for doc in documents for r in re[doc]["relations"]]
    by_id = {e["entity_id"]: e for e in sources}
    kept = {eid for eid, e in by_id.items() if e["confidence"] >= threshold}
    mapping = {eid: eid for eid in sorted(kept)}
    memberships = {
        eid: member_record(by_id[eid], documents[by_id[eid]["document_id"]], None)
        for eid in mapping
    }
    keys = defaultdict(dict)
    for eid in mapping:
        e = by_id[eid]
        keys[e["document_id"]][e["start"], e["end"]] = e
    supported = defaultdict(list)
    for doc, result in ner.items():
        definitions = result["abbreviations"]
        expansions = defaultdict(set)
        for d in definitions:
            expansions[d["short_form"]].add(d["long_form"])
        for d in definitions:
            left = keys[doc].get((d["long_start"], d["long_end"]))
            right = keys[doc].get((d["short_start"], d["short_end"]))
            if not left or not right or len(expansions[d["short_form"]]) != 1:
                continue
            ids = (left["entity_id"], right["entity_id"])
            if (
                left["entity_types"] == right["entity_types"]
                and len(left["entity_types"]) == 1
                and not any(memberships[i]["quality_flags"] for i in ids)
            ):
                supported[ids].append(d)
    incident = Counter(eid for pair in supported for eid in pair)
    merges = []
    for (left, right), evidence in sorted(supported.items()):
        # Только пары с прямым подтверждением и без конкурирующего определения.
        if incident[left] == incident[right] == 1:
            mapping[right] = left
            merges.append(dict(representative=left, source_ids=[left, right], evidence=evidence))
    final = defaultdict(list)
    for eid, target in mapping.items():
        final[target].append(memberships[eid])
    return dict(
        pre_entities=len(sources),
        kept_before_er=len(kept),
        merge_groups=merges,
        mapping=mapping,
        entities=dict(final),
        relations=[r for r in relations if r["head_id"] in kept and r["tail_id"] in kept],
        unique_source_relations=len(relations),
    )


def profiles(documents, resolution):
    entities = []
    for eid, members in sorted(resolution["entities"].items()):
        rep = next(m["source_entity"] for m in members if m["source_entity"]["entity_id"] == eid)
        doc = documents[rep["document_id"]]
        aliases, evidence = set(), []
        for member in members:
            e, ctx = member["source_entity"], member["context"]
            aliases.update(e["normalized_forms"])
            for mention in e["source_mentions"]:
                for d in mention["abbreviation_candidates"]:
                    if class_form(e["surface_text"]) in {
                        class_form(d["long_form"]),
                        class_form(d["short_form"]),
                    }:
                        aliases.update((d["long_form"], d["short_form"]))
            evidence.append(
                dict(
                    document_id=doc["document_id"],
                    revision_id=doc["revision_id"],
                    source_url=doc["source_url"],
                    source_entity_id=e["entity_id"],
                    source_mention_ids=member["source_mention_ids"],
                    start=ctx["start"],
                    end=ctx["end"],
                    text=ctx["text"],
                    mention_start=e["start"],
                    mention_end=e["end"],
                    mention_text=e["surface_text"],
                )
            )
        entities.append(
            Profile(
                eid,
                doc["document_id"],
                rep["surface_text"],
                tuple(rep["entity_types"]),
                tuple(sorted(aliases)),
                tuple(evidence),
            )
        )
    return entities


def checked_entities(documents, resolution):
    by = resolution["entities"]
    result = []
    for entity in profiles(documents, resolution):
        doc = documents[entity.document_id]
        expansions = defaultdict(set)
        members = by[entity.entity_id]
        require(
            bool(entity.name.strip() and entity.entity_types and entity.evidence),
            "Missing profile fields",
        )
        for evidence, member in zip(entity.evidence, members, strict=True):
            source = member["source_entity"]
            require(
                doc["document_id"]
                == evidence["document_id"]
                == member["context"]["document_id"]
                == source["document_id"]
                and source["entity_id"] == member["context"]["source_entity_id"]
                and resolution["mapping"][source["entity_id"]] == entity.entity_id
                and (source["start"], source["end"])
                == (
                    evidence["start"] + member["context"]["mention_start"],
                    evidence["start"] + member["context"]["mention_end"],
                )
                and evidence["start"] <= source["start"] < source["end"] <= evidence["end"],
                "Inconsistent entity provenance",
            )
            for keys in [
                ("start", "end", "text"),
                ("mention_start", "mention_end", "mention_text"),
            ]:
                validate_span(doc["text"], *(evidence[k] for k in keys))
            mentions = source["source_mentions"]
            require(
                bool(mentions)
                and sorted(m["mention_id"] for m in mentions)
                == sorted(evidence["source_mention_ids"]),
                "Missing source mentions",
            )
            for mention in mentions:
                require(
                    (
                        mention["document_id"],
                        mention["revision_id"],
                        mention["start"],
                        mention["end"],
                        mention["surface_text"],
                    )
                    == (
                        doc["document_id"],
                        doc["revision_id"],
                        source["start"],
                        source["end"],
                        source["surface_text"],
                    ),
                    "Source mention identity differs from entity",
                )
                for item in mention["abbreviation_candidates"]:
                    for key in ("short", "long"):
                        validate_span(
                            doc["text"],
                            item[key + "_start"],
                            item[key + "_end"],
                            item[key + "_form"],
                        )
                    short, long = fold(item["short_form"]), fold(item["long_form"])
                    # Учитываем раскрытие, привязанное к форме члена профиля в источнике.
                    if fold(source["surface_text"]) in (short, long):
                        expansions[short].add(long)
        result.append(
            dict(
                entity_id=entity.entity_id,
                document_id=entity.document_id,
                name=entity.name,
                entity_types=list(entity.entity_types),
                topic=doc["topic"],
                evidence=list(entity.evidence),
                expansions={k: sorted(v) for k, v in sorted(expansions.items())},
            )
        )
    return result


def enrich_profiles(rows, documents, resolution):
    aliases = {p.entity_id: p.aliases for p in profiles(documents, resolution)}
    return [
        row
        | dict(
            aliases=list(aliases[row["entity_id"]]),
            confidence=max(
                m["source_entity"]["confidence"] for m in resolution["entities"][row["entity_id"]]
            ),
        )
        for row in rows
    ]


def extract_windows(entities, documents, geometry, tokenizer, window):
    rows, truncated = [], 0
    for entity in entities:
        unique = defaultdict(list)
        for evidence in entity["evidence"]:
            doc_id = evidence["document_id"]
            text = documents[doc_id]["text"]
            start, end = evidence["mention_start"], evidence["mention_end"]
            left, right = geometry[doc_id].window(window, start, end)
            lo, hi = fit_window(tokenizer, text, entity["name"], left, right, start, end)
            truncated += (left, right) != (lo, hi)
            unique[text[lo:hi]].append(
                dict(
                    document_id=doc_id,
                    revision_id=evidence["revision_id"],
                    source_url=evidence["source_url"],
                    text_sha256=documents[doc_id]["text_sha256"],
                    source_entity_id=evidence["source_entity_id"],
                    source_mention_ids=evidence["source_mention_ids"],
                    mention_start=start,
                    mention_end=end,
                    mention_text=evidence["mention_text"],
                    window_start=left,
                    window_end=right,
                    input_start=lo,
                    input_end=hi,
                )
            )
        if not unique or any(not fragment.strip() for fragment in unique):
            raise ValueError(f"Missing context for {entity['entity_id']}")
        rows.append(
            dict(
                entity_id=entity["entity_id"],
                contexts=[
                    dict(text=fragment, input=entity["name"] + ". " + fragment, provenance=refs)
                    for fragment, refs in unique.items()
                ],
            )
        )
    return rows, truncated


def normalized(vectors):
    values = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if not np.isfinite(values).all() or not np.isfinite(norms).all() or np.any(norms == 0):
        raise ValueError("Nonfinite or zero embedding")
    return values / norms


def mean_embeddings(vectors):
    values = np.asarray(vectors, dtype=np.float32)
    if not len(values) or not np.allclose(np.linalg.norm(values, axis=1), 1, rtol=0, atol=2e-6):
        raise ValueError("Expected individual L2-normalized embeddings")
    mean = values.mean(axis=0, dtype=np.float64)
    normalized(mean[None, :])
    return mean


def fold(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def build_payload(identity, documents, resolution):
    nodes, edges = {}, {}

    def key(i):
        return identity["graph_namespace"] + ":" + i

    def properties(local_id, data):
        return graph_properties(data, key(local_id), identity)

    def node(identity, label, data):
        require(key(identity) not in nodes, "Duplicate graph node")
        nodes[key(identity)] = dict(label=label, properties=properties(identity, data))

    def edge(identity, kind, head, tail, data):
        require(key(identity) not in edges, "Duplicate graph relation")
        require(key(head) in nodes and key(tail) in nodes, "Missing graph endpoint")
        edges[key(identity)] = dict(
            type=kind, head=key(head), tail=key(tail), properties=properties(identity, data)
        )

    for did, doc in documents.items():
        node(did, "RELEXDocument", doc)
    source_entities = {}
    for eid, members in resolution["entities"].items():
        rep = next(m for m in members if m["source_entity"]["entity_id"] == eid)
        e = rep["source_entity"]
        did = e["document_id"]
        doc = documents[did]
        offsets = []
        for m in members:
            original, ctx = m["source_entity"], m["context"]
            require(
                original["document_id"] == did == ctx["document_id"],
                "ER crossed a document boundary",
            )
            validate_span(doc["text"], original["start"], original["end"], original["surface_text"])
            validate_span(doc["text"], ctx["start"], ctx["end"], ctx["text"])
            source_entities[original["entity_id"]] = original
            offsets.append({k: original[k] for k in ("entity_id", "start", "end", "surface_text")})
        node(
            eid,
            "RELEXEntity",
            dict(
                entity_id=eid,
                document_id=did,
                name=e["surface_text"],
                entity_types=e["entity_types"],
                aliases=sorted(
                    {a for m in members for a in m["source_entity"]["normalized_forms"]}
                ),
                source_offsets=offsets,
                members=members,
                max_member_confidence=max(m["source_entity"]["confidence"] for m in members),
                representative_context=rep["context"],
                revision_id=doc["revision_id"],
            ),
        )
        edge(
            "mention:" + eid,
            "RELEX_MENTIONS",
            did,
            eid,
            dict(document_id=did, revision_id=doc["revision_id"], source_offsets=offsets),
        )
    mapping = resolution["mapping"]
    require(set(mapping) == set(source_entities), "ER provenance coverage mismatch")
    for row in resolution["relations"]:
        h, t, doc = (
            source_entities[row["head_id"]],
            source_entities[row["tail_id"]],
            documents[row["document_id"]],
        )
        require(h["document_id"] == t["document_id"] == doc["document_id"], "Cross-document fact")
        for window in row["evidence"]:
            validate_span(doc["text"], window["start"], window["end"], window["text"])
            for original in (h, t):
                require(
                    original["entity_id"] in window["entity_ids"], "Fact source missing from window"
                )
        head, tail = mapping[row["head_id"]], mapping[row["tail_id"]]
        edge(
            row["triple_id"],
            "RELEX_REL",
            head,
            tail,
            dict(
                row,
                head_id=head,
                tail_id=tail,
                source_relation=row,
                revision_id=doc["revision_id"],
                factual=True,
            ),
        )
    return list(nodes.values()), list(edges.values())
