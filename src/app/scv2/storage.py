"""Storage API. Единственный writer, durable intent и повторяемая публикация."""

import json
from contextlib import contextmanager
from time import perf_counter

from sqlalchemy import insert, select, update

from . import database as db
from . import schema
from .graph import DIRECTIONS, batches, concept_rows
from .kernel import canonical, digest
from .state import apply_delta, math_digest, mathematical_state, pack_vectors
from .vectors import COLLECTIONS


def generation_provenance(identity):
    return dict(
        storage_contract="SCV2-STORAGE-001/1",
        source_generation=identity["source_generation"],
        source_commit=identity.get("source_commit"),
        config_hash=identity["config_hash"],
        entity_recipe_hash=identity["recipe_hash"],
        dense_recipe_hash=identity["dense_recipe"],
        graph_namespace=identity["graph_namespace"],
        graph_fingerprint=identity["graph_fingerprint"],
        qdrant_collections=COLLECTIONS,
    )


class Storage:
    def __init__(self, engine, graph, vectors):
        self.engine = engine
        self.graph = graph
        self.vectors = vectors

    @contextmanager
    def reader(self):
        with db.locked(self.engine, reader=True) as session:
            state = db.singleton(session)
            yield state["current_id"], session

    @contextmanager
    def read(self):
        with self.reader() as (generation, session):
            state = db.singleton(session)
            yield generation, db.load_catalog(session, self.graph, state["identity"])

    def _ledger(self, session, update_id):
        return (
            session.execute(select(schema.ledger).where(schema.ledger.c.id == update_id))
            .mappings()
            .one()
        )

    def _verify(self, session, identity, manifest):
        started = perf_counter()
        catalog = db.load_catalog(session, self.graph, identity)
        if math_digest(catalog) != manifest["math_digest"]:
            raise ValueError("Database mathematical state differs")
        elapsed = perf_counter() - started
        if db.stored_corpus_digest(session, identity["dense_recipe"]) != manifest["corpus_digest"]:
            raise ValueError("Database corpus differs")
        counts, checksum = self.graph.digest()
        if "graph_digest" in manifest and (
            checksum != manifest["graph_digest"] or counts != manifest["counts"]
        ):
            raise ValueError("Exact graph readback differs")
        vector_counts = {
            role: self.vectors.verify(role, db.points(session, role))
            for role in ("chunks", "entities")
        }
        return dict(
            state_load_seconds=elapsed,
            graph_counts=counts,
            graph_digest=checksum,
            vector_counts=vector_counts,
            state_bytes=db.state_bytes(session),
        )

    def verify(self):
        with db.locked(self.engine, reader=True) as session:
            state = db.singleton(session)
            manifest = self._ledger(session, state["current_id"])["manifest"]
            db.verify_publication(session, state["current_id"], manifest)
            return self._verify(session, state["identity"], manifest)

    def bootstrap(self, source):
        # Повторный запуск начального импорта перечитывает только закреплённый источник.
        documents, chunks, catalog, identity, manifest = source.load()
        manifest = manifest | generation_provenance(identity)
        request_hash = digest(["initial", identity["source_hashes"]])
        update_id = db.stable_id("generation", request_hash)
        with db.locked(self.engine) as session:
            state = db.singleton(session)
            if state is None:
                # Только пустой dedicated store. Уже добавленные legacy PG rows не затрагиваются.
                if any(
                    next(iter(self.graph.rows(kind)), None) is not None
                    for kind in ("nodes", "edges")
                ):
                    raise ValueError("Initial target graph must be empty")
                self.vectors.prepare()
                for role in ("chunks", "entities"):
                    self.vectors.verify(role, [])
                session.execute(
                    insert(schema.generation).values(id=1, identity=identity, pending_id=update_id)
                )
                session.execute(
                    insert(schema.ledger).values(
                        id=update_id, request_hash=request_hash, status="pending", manifest=manifest
                    )
                )
                mapping, _ = db.put_documents(
                    session, documents, chunks, identity["dense_recipe"], update_id
                )
                db.save_entities(session, catalog.entities.values(), mapping, update_id)
                db.save_state(session, mathematical_state(catalog.snapshot()))
                session.commit()
            elif state["identity"] != identity:
                raise ValueError("Different initial snapshot")
            elif state["pending_id"] != update_id:
                if (
                    state["pending_id"] is None
                    and self._ledger(session, update_id)["status"] == "verified"
                ):
                    return update_id
                raise RuntimeError("Another update is pending")
            ledger = self._ledger(session, update_id)
            if ledger["status"] != "pending":
                raise RuntimeError("Initial import is quarantined")
            manifest = ledger["manifest"]
            self.graph.prepare()
            self.vectors.prepare()
            for kind in ("nodes", "edges"):
                self.graph.write(kind, source.graph_rows(kind))
            for role in ("chunks", "entities"):
                self.vectors.write(role, db.points(session, role, update_id))
            self._verify(session, identity, manifest)
            db.publish(session, update_id, manifest)
            return update_id

    def append(self, documents, chunks, entities, nodes, edges, *, expected_parent=None):
        """Готовые документы/chunks (row, FP64), Entity и RELEX payload без концептов."""
        documents, chunks, entities = list(documents), list(chunks), list(entities)
        nodes, edges = list(nodes), list(edges)
        if not any((documents, chunks, entities, nodes, edges)):
            with db.locked(self.engine, reader=True) as session:
                return db.singleton(session)["current_id"]
        request_hash = digest(
            [
                documents,
                [[c, pack_vectors(v, (384,)).hex()] for c, v in chunks],
                sorted((e.entity_id, e.fingerprint) for e in entities),
                nodes,
                edges,
            ]
        )
        update_id = db.stable_id("generation", request_hash)
        with db.locked(self.engine) as session:
            state = db.singleton(session)
            if state is None or state["current_id"] is None:
                raise RuntimeError("Initial import required")
            if expected_parent is not None and state["current_id"] != expected_parent:
                raise RuntimeError("Родительское поколение изменилось, повторите проверку дублей")
            old = (
                session.execute(
                    select(schema.ledger).where(schema.ledger.c.request_hash == request_hash)
                )
                .mappings()
                .one_or_none()
            )
            if old is not None and old["status"] == "verified" and state["pending_id"] is None:
                return old["id"]
            if state["pending_id"] is not None:
                if state["pending_id"] != update_id:
                    raise RuntimeError("Resume pending update before another append")
                return self._finish_delta(session, state, update_id)
            identity = state["identity"]
            catalog = db.load_catalog(session, self.graph, identity)
            previous_manifest = self._ledger(session, state["current_id"])["manifest"]
            if math_digest(catalog) != previous_manifest["math_digest"]:
                raise ValueError("Current state differs from its manifest")
            db.verify_publication(session, state["current_id"], previous_manifest)
            if (
                db.stored_corpus_digest(session, identity["dense_recipe"])
                != previous_manifest["corpus_digest"]
            ):
                raise ValueError("Current corpus differs from its manifest")
            before = mathematical_state(catalog.snapshot())
            old_concepts = dict(catalog.concepts)
            existing_ids = set(catalog.entities)
            by_doc = {row["document_id"]: row for row in documents}
            for entity in entities:
                db.check_profile(entity, by_doc[entity.document_id])
            incoming = apply_delta(catalog, entities, threads=identity["threads"])
            mapping, new_docs = db.put_documents(
                session, documents, chunks, identity["dense_recipe"], update_id
            )
            if not incoming and not new_docs:
                for kind, group in (("nodes", nodes), ("edges", edges)):
                    wanted = {row["properties"]["key"]: row for row in group}
                    actual = {
                        row["properties"]["key"]: row
                        for row in self.graph.rows(kind)
                        if row["properties"]["key"] in wanted
                    }
                    if digest(wanted) != digest(actual):
                        raise ValueError("Repeated graph input differs")
                return state["current_id"]
            if set(incoming) & existing_ids or any(
                catalog.entities[e].document_id not in new_docs for e in incoming
            ):
                raise ValueError("New entities must belong to new documents")
            self._validate_delta_graph(nodes, edges, identity, new_docs, by_doc, catalog, incoming)
            db.save_entities(session, (catalog.entities[e] for e in incoming), mapping, update_id)
            db.save_state(session, mathematical_state(catalog.snapshot()), before)
            manifest = dict(
                math_digest=math_digest(catalog),
                source_generation=identity["source_generation"],
                parent=str(state["current_id"]),
                request_hash=request_hash,
            )
            manifest = manifest | generation_provenance(identity)
            manifest["corpus_digest"] = db.stored_corpus_digest(session, identity["dense_recipe"])
            patches = list(self._patches(old_concepts, catalog, identity, update_id, nodes, edges))
            changes = {"nodes": {}, "edges": {}}
            for patch in patches:
                kind = patch["kind"]
                if kind.startswith("delete_"):
                    changes[kind[7:]][patch["key"]] = None
                else:
                    changes[kind][patch["key"]] = patch["row"]
            current_counts, current_checksum = self.graph.digest()
            if (
                current_counts != previous_manifest["counts"]
                or current_checksum != previous_manifest["graph_digest"]
            ):
                raise ValueError("Current graph differs from its manifest")
            counts, checksum = self.graph.digest(changes)
            manifest.update(graph_digest=checksum, counts=counts)
            session.execute(
                insert(schema.ledger).values(
                    id=update_id,
                    parent_id=state["current_id"],
                    request_hash=request_hash,
                    status="pending",
                    manifest=manifest,
                )
            )
            for batch in batches(patches):
                session.execute(
                    insert(schema.patch), [row | {"row": canonical(row["row"])} for row in batch]
                )
            session.execute(update(schema.generation).values(pending_id=update_id))
            session.commit()
            return self._finish_delta(session, state, update_id)

    @staticmethod
    def _validate_delta_graph(nodes, edges, identity, doc_ids, documents, catalog, incoming):
        namespace = identity["graph_namespace"]
        expected = {namespace + ":" + key: "RELEXDocument" for key in doc_ids} | {
            namespace + ":" + key: "RELEXEntity" for key in incoming
        }
        by_key = {}
        for node in nodes:
            p = node["properties"]
            key, label = p["key"], node["label"]
            if (
                key in by_key
                or expected.get(key) != label
                or p["namespace"] != namespace
                or p["fingerprint"] != identity["graph_fingerprint"]
            ):
                raise ValueError("Unexpected delta graph node")
            if label == "RELEXDocument":
                doc = documents[p["document_id"]]
                if key != namespace + ":" + doc["document_id"] or any(
                    p[k] != doc[k] for k in ("text", "revision_id", "text_sha256")
                ):
                    raise ValueError("Document payload mismatch")
            else:
                e = catalog.entities[p["entity_id"]]
                if (
                    key != namespace + ":" + e.entity_id
                    or p["document_id"] != e.document_id
                    or p["revision_id"] != documents[e.document_id]["revision_id"]
                ):
                    raise ValueError("Entity payload mismatch")
                for span in json.loads(p["source_offsets_json"]):
                    doc = documents[e.document_id]
                    if not (
                        0 <= span["start"] < span["end"] <= len(doc["text"])
                        and doc["text"][span["start"] : span["end"]] == span["surface_text"]
                    ):
                        raise ValueError("Invalid graph entity offset")
            by_key[key] = p
        if by_key.keys() != expected.keys():
            raise ValueError("Delta node coverage mismatch")
        seen, mentions = set(), set()
        for edge in edges:
            p = edge["properties"]
            head, tail, kind = edge["head"], edge["tail"], edge["type"]
            if (
                p["key"] in seen
                or p["namespace"] != namespace
                or p["fingerprint"] != identity["graph_fingerprint"]
                or kind not in ("RELEX_MENTIONS", "RELEX_REL")
                or (expected.get(head), expected.get(tail)) != DIRECTIONS[kind]
                or by_key[head]["document_id"] != by_key[tail]["document_id"]
            ):
                raise ValueError("Invalid prepared relationship")
            doc = documents[by_key[head]["document_id"]]
            if p["revision_id"] != doc["revision_id"]:
                raise ValueError("Relationship revision mismatch")
            seen.add(p["key"])
            if kind == "RELEX_MENTIONS":
                if tail in mentions:
                    raise ValueError("Duplicate mention")
                mentions.add(tail)
            else:
                if p["factual"] is not True or not json.loads(p["evidence_json"]):
                    raise ValueError("Invalid factual RELEX_REL")
                for evidence in json.loads(p["evidence_json"]):
                    if not (
                        0 <= evidence["start"] < evidence["end"] <= len(doc["text"])
                        and doc["text"][evidence["start"] : evidence["end"]] == evidence["text"]
                    ):
                        raise ValueError("Invalid factual evidence offset")
        if mentions != {namespace + ":" + key for key in incoming}:
            raise ValueError("Missing mention")

    @staticmethod
    def _patches(before, catalog, identity, update_id, nodes, edges):
        ns = identity["graph_namespace"] + ":"
        generation = str(update_id)
        for key in sorted(before.keys() | catalog.concepts.keys()):
            old, new = before.get(key), catalog.concepts.get(key)
            if old == new:
                continue
            if old is not None:
                removed = old.set_members - (new.set_members if new else set())
                for eid in sorted(removed):
                    yield dict(
                        update_id=update_id,
                        kind="delete_edges",
                        key=ns + "scv2-membership:" + digest([eid, key]),
                        row={},
                    )
            if new is None:
                yield dict(update_id=update_id, kind="delete_nodes", key=ns + key, row={})
            else:
                node, members = concept_rows(new, catalog, identity, generation)
                nodes.append(node)
                edges.extend(members.values())
        for kind, group in (("nodes", nodes), ("edges", edges)):
            for row in group:
                yield dict(update_id=update_id, kind=kind, key=row["properties"]["key"], row=row)

    def _finish_delta(self, session, state, update_id):
        ledger = self._ledger(session, update_id)
        if ledger["status"] != "pending":
            raise ValueError("Invalid update status")
        for kind in ("delete_edges", "delete_nodes", "nodes", "edges"):
            rows = session.execute(
                select(schema.patch)
                .where(schema.patch.c.update_id == update_id, schema.patch.c.kind == kind)
                .order_by(schema.patch.c.key)
            ).mappings()
            if kind.startswith("delete_"):
                self.graph.remove(kind[7:], (r["key"] for r in rows))
            else:
                self.graph.write(kind, (json.loads(r["row"]) for r in rows))
        for role in ("chunks", "entities"):
            self.vectors.write(role, db.points(session, role, update_id))
        manifest = ledger["manifest"]
        self._verify(session, state["identity"], manifest)
        db.publish(session, update_id, manifest)
        return update_id

    def resume(self, *, expected_pending=None):
        with db.locked(self.engine) as session:
            state = db.singleton(session)
            if expected_pending is not None and (
                state is None or state["pending_id"] != expected_pending
            ):
                raise RuntimeError("Pending generation changed")
            if state is None or state["pending_id"] is None:
                return state["current_id"] if state else None
            if state["current_id"] is None:
                raise RuntimeError("Resume initial import with the pinned Corpus200 source")
            return self._finish_delta(session, state, state["pending_id"])
