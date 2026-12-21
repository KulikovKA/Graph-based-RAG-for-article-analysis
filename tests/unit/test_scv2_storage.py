"""Синтетические проверки математического состояния без inference."""

import json
from fractions import Fraction
from math import cos, radians, sin

import numpy as np
import pytest
from threadpoolctl import threadpool_limits

from app.scv2.ee import ee_edges
from app.scv2.kernel import Catalog, Config, Entity, digest, nesting_pairs
from app.scv2.state import (
    apply_delta,
    entity_row,
    mathematical_state,
    pack_vectors,
    read_entity,
    restore,
    unpack_vectors,
)

RECIPE = "a" * 64
CONFIG = Config.from_dict(
    dict(ec=dict(name=0.91, context=0.87), cc=dict(name=0.93, context=0.90), delta="1/20")
)


def entity(key, angle=0, context=None, doc=None, types=("METHOD",)):
    document = doc or f"doc-{key}"
    vector = np.zeros((2, 384))
    for channel, deg in enumerate((angle, angle if context is None else context)):
        vector[channel, :2] = [cos(radians(deg)), sin(radians(deg))]
    vector[1] *= 0.5
    profile = dict(
        entity_id=key,
        document_id=document,
        name=key,
        entity_types=list(types),
        expansions={},
        evidence=[dict(document_id=document, revision_id="r1")],
    )
    return Entity.create(profile, [dict(text=key, provenance=[{}])], vector, RECIPE)


def identity(catalog):
    return dict(
        config=catalog.config.to_dict(),
        config_hash=catalog.config_hash,
        namespace=catalog.namespace,
        recipe_hash=RECIPE,
    )


def restored(catalog):
    rows = [read_entity(entity_row(e, None)) for e in catalog.entities.values()]
    state = json.loads(json.dumps(catalog.snapshot()))
    return restore(rows, identity(catalog), state)


def math_state(catalog):
    return digest(mathematical_state(catalog.snapshot()))


def reference_append(base, new):
    # Порядок операций из pinned run_catalog с обычной JSON-сериализацией и событиями.
    reference = Catalog([*base.entities.values(), *new], base.config, base.namespace, RECIPE)
    reference.restore(json.loads(json.dumps(base.snapshot())))
    previous = {c.key for c in reference.concepts.values()}
    incoming = {e.entity_id for e in new}
    with threadpool_limits(limits=1):
        edges, _ = ee_edges(reference.entities, incoming)
        pairs = [(a, b) for a, b, _, _ in edges]
        reference.add_edges(pairs)
        concepts = sorted(reference.concepts)
        for key in sorted(incoming):
            reference.append_batch(concepts, key)
        if pairs:
            reference.initialize({key for pair in pairs for key in pair})
        changed = sorted(c.concept_id for c in reference.concepts.values() if c.key not in previous)
        done = set(reference.concepts) - set(changed)
        for key in changed:
            reference.enqueue(
                reference.concepts[key], [reference.concepts[k] for k in sorted(done)]
            )
            done.add(key)
        if changed:
            reference.retry_nesting()
        while reference.merge_next():
            pass
    return reference


def test_fp64_and_fingerprint():
    e = entity("a", 19)
    raw = pack_vectors(e.vectors, (2, 384))
    assert raw == e.vectors.astype("<f8").tobytes()
    assert read_entity(entity_row(e, None)).fingerprint == e.fingerprint
    assert unpack_vectors(raw, (2, 384)).tobytes() == raw
    with pytest.raises(ValueError):
        unpack_vectors(raw[:-1], (2, 384))
    with pytest.raises(ValueError):
        pack_vectors(np.zeros((2, 384)), (2, 384))
    bad = entity_row(e, None) | {"fingerprint": "bad"}
    with pytest.raises(ValueError):
        read_entity(bad)


def test_append_json_parity_and_exact_dedup():
    base = Catalog([entity("a"), entity("b"), entity("c", 50), entity("d", 50)], CONFIG, "test")
    base.add_edges([("a", "b"), ("c", "d")])
    base.initialize(base.entities)
    base.prepare_cc()
    while base.merge_next():
        pass
    new = [entity("e", 24), entity("f", 90), entity("g", 90)]
    reference = reference_append(base, new)
    db = restored(base)
    assert math_state(db) == math_state(base)
    assert apply_delta(db, [], threads=1) == []
    assert math_state(db) == math_state(base)
    decisions = []

    def record(operation, *, started=None, **fields):
        decisions.append(dict(operation=operation, **fields))
        return 0

    db.event = record
    assert apply_delta(db, new, threads=1) == ["e", "f", "g"]

    def decision_rows(events):
        return [
            {k: v for k, v in row.items() if k not in ("event_id", "source_event")}
            for row in events
            if row["operation"] in ("append", "initialize", "merge", "exact_dedup")
        ]

    assert digest(decision_rows(decisions)) == digest(
        decision_rows(reference.events[len(base.events) :])
    )
    assert math_state(db) == math_state(reference)
    assert {c.members for c in db.concepts.values()} == {("a", "b", "e"), ("c", "d"), ("f", "g")}
    assert apply_delta(db, new, threads=1) == []
    assert math_state(db) == math_state(reference)
    with pytest.raises(ValueError, match="fingerprint"):
        apply_delta(db, [entity("a", 20)], threads=1)


def add_concept(catalog, cid, members):
    trial = catalog.stabilize(members)
    assert trial.reason == "PASS"
    catalog.put(catalog.concept(cid, 1, trial, members, []))


def test_cc_fraction_retired_and_retry_roundtrip():
    base = Catalog([entity(k) for k in "1234567"], CONFIG, "test")
    for cid, members in (("a", "12"), ("b", "34"), ("x", "125"), ("y", "3467")):
        add_concept(base, cid, members)
    base.prepare_cc()
    assert base.merge_next()
    assert base.nesting_rejected
    first = restored(base)
    assert math_state(first) == math_state(base)
    assert all(isinstance(item[0][0], Fraction) for item in first.nesting_rejected)
    while base.merge_next():
        pass
    while first.merge_next():
        pass
    assert math_state(first) == math_state(base)
    assert {c.members for c in first.concepts.values()} == {tuple("1234"), tuple("1234567")}
    assert set(first.versions) - first.concepts.keys()
    assert len(nesting_pairs(list(first.concepts.values()))) == 1
    assert math_state(restored(first)) == math_state(first)


def test_guard_and_invalid_edges_and_candidates():
    rows = [entity("a"), entity("b", types=("RESULT",)), entity("c")]
    catalog = Catalog(rows, CONFIG, "test")
    pairs, _ = ee_edges(catalog.entities, catalog.entities)
    assert [(a, b) for a, b, _, _ in pairs] == [("a", "c")]
    state = catalog.snapshot()
    state["edges"] = [("a", "a")]
    with pytest.raises(ValueError):
        restore(rows, identity(catalog), state)
    state["edges"] = []
    state["queue"] = [("1/3", [["a", "b"], ["b", "c"]], ["x", 1], ["y", 1], [1.0, 1.0])]
    with pytest.raises(ValueError):
        restore(rows, identity(catalog), state)


def test_retired_concept_id_recreated_with_next_version():
    base = Catalog([entity("a"), entity("b")], CONFIG, "test")
    base.add_edges([("a", "b")])
    base.initialize(base.entities)
    (cid,) = base.concepts
    base.remove(cid)
    db = restored(base)
    assert db.versions[cid] == 1 and cid not in db.concepts
    base.initialize(base.entities)
    db.initialize(db.entities)
    assert db.concepts[cid].version == 2
    assert math_state(db) == math_state(base)
