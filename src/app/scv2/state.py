"""Обязательное состояние каталога и инкремент без моделей и файлов."""

import json
from dataclasses import replace
from fractions import Fraction

import numpy as np
from threadpoolctl import threadpool_limits
from tqdm import tqdm

from .ee import ee_edges
from .kernel import DIMENSION, Catalog, Config, Entity, digest, unit

VECTOR_BYTES = DIMENSION * 8


def pack_vectors(values, shape):
    data = np.asarray(values, dtype="<f8")
    if data.shape != shape:
        raise ValueError(f"Expected shape {shape}")
    unit(data)
    return data.tobytes()


def unpack_vectors(raw, shape):
    if len(raw) != int(np.prod(shape)) * 8:
        raise ValueError("Invalid FP64 byte length")
    data = np.frombuffer(raw, dtype="<f8").reshape(shape)
    unit(data)
    return data


class StorageCatalog(Catalog):
    # ID и решения ядра не зависят от event IDs. Не накапливаем журнал сравнений.
    def event(self, operation, *, started=None, **fields):
        return 0

    def put(self, concept):
        super().put(replace(concept, events=()))


def mathematical_state(state):
    return {
        "concepts": [dict(row, events=[]) for row in state["concepts"]],
        "versions": state["versions"],
        "edges": state["edges"],
        "queue": state["queue"],
        "nesting_rejected": state["nesting_rejected"],
    }


def restore(entities, identity, state):
    entities = list(entities)
    catalog = StorageCatalog(
        entities,
        Config.from_dict(identity["config"]),
        identity["namespace"],
        identity["recipe_hash"],
    )
    if catalog.config_hash != identity["config_hash"]:
        raise ValueError("Config or recipe hash mismatch")
    if any(e.recipe_hash != identity["recipe_hash"] for e in entities):
        raise ValueError("Entity recipe mismatch")
    versions = state["versions"]
    for row in state["concepts"]:
        members = row["members"]
        if (
            list(members) != sorted(set(members))
            or len(members) < 2
            or versions.get(row["concept_id"]) != row["version"]
            or row["version"] < 1
            or list(row["documents"]) != list(catalog.documents(members))
            or len(row["documents"]) < 2
            or row["representative"] not in members
            or catalog.entities[row["representative"]].name != row["name"]
            or len(row["scores"]) != len(members)
            or not set(row["seeds"]) <= catalog.entities.keys()
        ):
            raise ValueError("Invalid active concept")
        pack_vectors(row["sums"], (2, DIMENSION))
        scores = np.asarray(row["scores"])
        if (
            scores.shape != (len(members), 2)
            or not np.isfinite(scores).all()
            or not ((scores >= -1) & (scores <= 1)).all()
        ):
            raise ValueError("Invalid membership scores")
    if any(type(n) is not int or n < 1 for n in versions.values()):
        raise ValueError("Invalid concept version counter")
    pairs = [tuple(pair) for pair in state["edges"]]
    if len(set(pairs)) != len(pairs) or any(
        a >= b or a not in catalog.entities or b not in catalog.entities for a, b in pairs
    ):
        raise ValueError("Invalid EE adjacency")
    for entry, dependencies in [(entry, ()) for entry in state["queue"]] + list(
        state["nesting_rejected"]
    ):
        priority, members, a, b, scores = entry
        first, second = map(set, members)
        if (
            not first
            or not second
            or first == second
            or first < second
            or second < first
            or a == b
            or tuple(members[0]) >= tuple(members[1])
            or any(list(group) != sorted(set(group)) for group in members)
            or not first | second <= catalog.entities.keys()
            or Fraction(priority) != -Fraction(len(first & second), len(first | second))
            or any(not 0 < key[1] <= versions.get(key[0], 0) for key in (a, b, *dependencies))
            or len(scores) != 2
            or not all(-1 <= value <= 1 for value in scores)
        ):
            raise ValueError("Invalid CC priority or dependency")
    catalog.restore(
        mathematical_state(state)
        | {
            "events": [],
            "cc_counts": {},
            "cc_histogram": None,
        }
    )
    for entry in catalog.queue + [entry for entry, _ in catalog.nesting_rejected]:
        for members, key in zip(entry[1], entry[2:4], strict=True):
            if catalog.active(key) and catalog.concepts[key[0]].members != members:
                raise ValueError("CC membership/version mismatch")
    return catalog


def entity_row(entity, revision_id):
    return dict(
        entity_id=entity.entity_id,
        revision_id=revision_id,
        profile=entity.profile_json,
        windows=entity.windows_json,
        vectors=pack_vectors(entity.vectors, (2, DIMENSION)),
        recipe_hash=entity.recipe_hash,
        fingerprint=entity.fingerprint,
    )


def read_entity(row):
    entity = Entity.create(
        json.loads(row["profile"]),
        json.loads(row["windows"]),
        unpack_vectors(row["vectors"], (2, DIMENSION)),
        row["recipe_hash"],
    )
    if (entity.entity_id, entity.fingerprint) != (row["entity_id"], row["fingerprint"]):
        raise ValueError("Entity fingerprint mismatch")
    return entity


def math_digest(catalog):
    return digest(
        [
            catalog.config_hash,
            sorted((e.entity_id, e.fingerprint) for e in catalog.entities.values()),
            mathematical_state(catalog.snapshot()),
        ]
    )


def apply_delta(catalog, entities, *, threads):
    """Тот же порядок, что run_catalog на complete base."""
    entities = list(entities)
    incoming = {}
    revisions = {}
    for e in list(catalog.entities.values()) + list(entities):
        for evidence in e.profile["evidence"]:
            revision = evidence["revision_id"]
            if revisions.setdefault(e.document_id, revision) != revision:
                raise ValueError("Existing document revision changed")
    for entity in entities:
        before = catalog.entities.get(entity.entity_id, incoming.get(entity.entity_id))
        if before is not None:
            if before.fingerprint != entity.fingerprint:
                raise ValueError("Existing entity fingerprint changed")
        else:
            incoming[entity.entity_id] = entity
    if not incoming:
        return []
    recipe = {e.recipe_hash for e in catalog.entities.values()} or {
        e.recipe_hash for e in incoming.values()
    }
    if len(recipe) != 1 or any(e.recipe_hash not in recipe for e in incoming.values()):
        raise ValueError("Mixed vector recipes")
    catalog.entities.update(incoming)
    old_keys = {c.key for c in catalog.concepts.values()}
    with threadpool_limits(limits=threads):
        edges, _ = ee_edges(catalog.entities, incoming)
        pairs = [(a, b) for a, b, _, _ in edges]
        catalog.add_edges(pairs)
        concept_ids = sorted(catalog.concepts)
        for key in tqdm(sorted(incoming), desc="Append", unit="entity"):
            catalog.append_batch(concept_ids, key)
        if pairs:
            catalog.initialize({key for pair in pairs for key in pair})
        changed = sorted(c.concept_id for c in catalog.concepts.values() if c.key not in old_keys)
        done = set(catalog.concepts) - set(changed)
        for key in tqdm(changed, desc="Changed CC", unit="concept"):
            catalog.enqueue(catalog.concepts[key], [catalog.concepts[k] for k in sorted(done)])
            done.add(key)
        if changed:
            catalog.retry_nesting()
        with tqdm(desc="CC merge attempts", unit="pair") as progress:
            while catalog.queue and catalog.merge_next():
                progress.update()
    return sorted(incoming)
