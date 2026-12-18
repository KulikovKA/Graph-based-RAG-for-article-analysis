"""Однократное чтение запечатанного Corpus200. Модели не загружаются."""

import json
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import ijson
from tqdm import tqdm

from .database import check_profile, corpus_digest, normalized, validate_chunk
from .graph import DIRECTIONS, concept_records, dumps
from .kernel import Entity, digest
from .state import math_digest, mathematical_state, pack_vectors, restore

SOURCE_COMMIT = "9ae7ec99149d9c1b49a9a27ad52361895dfed8b2"
SOURCE_GENERATION = "cdc985d9513946d30a2ffe8a4c46b6f77b527bc9c354f8a6ace5339b9877d243"
REQUEST = "cab9430ade76b45740657556831241a0b0cb266f79b2a1664f84fed4ebc925b7"
NAMESPACE = "relex_corpus100_shared_concepts_v2"
FINGERPRINT = "7916b196b9d953e46e16b348e052c75b24121f197c487d87c63c086b1fc8dd6b"
GRAPH_DIGEST = "e15c789174d644df6b1c6541c8d306f0b84db13c6ca8d16aa454e2b38c1403ca"
COUNTS = dict(
    RELEXDocument=200,
    RELEXEntity=8425,
    RELEXConcept=988,
    RELEX_MENTIONS=8425,
    RELEX_REL=13506,
    HAS_SHARED_CONCEPT=12914,
)
HASHES = {
    "documents.jsonl": "4b0ab73f3b4762e7f21b593d5f71faff99aaf29a28c72b7a1706c0bf9dd492a7",
    "corpus.json": "07158c9e2491ced55438b029b096d6ac0a5646dcb21fec3eb7775031600e7f0e",
    "baseline-index.json": "431dd23092b9cf3c111fec1d64d6b1b111b7d124f6298586a026916b73ff75fb",
    "embedding.json": "2a46039b8af7bd2089f2c07bf71293d7902d3e7041c2ad67f9ffd0ed645837a6",
    "graph.json": "bab188f499df7b7234d846f8d848f94e4504e75d1a1de254779ae7993c8f1e8e",
    "CURRENT.json": "18816aba86f32812e83c8173a046e3caf5e07a722fbbdf00c856e450d5e810d8",
    "payload.json": "90f01ab7de250b6258a236346bdc6ec02633943af95d5b6457a13a78b7bc02ab",
    "verification.json": "1b238368c254519bf6373c75a87bfeea72e9328104f79fa72947ba27fe075ef2",
    "inputs.json": "8ced38bf20330540d088a642c5b0544c13f86f3ca7cb8924a22054c9e2ab66e2",
    "source.json": "73a9903c38eac00a2dfbce3fd0e582a8f621e1a0676ca8bd841e6ac1a20ca946",
    "entities.json": "cabaa15cdd334741afa7558f2258e8eb3747588214b3a0a51bc2a8481cf81517",
    "catalog.json": "9f31cc7b1eb578524774c3fbd21309931906a8e636f1729f809063b95dd347da",
    "memberships.json": "ef73981ccccfc5b76ec8e53ca48f2b0bc997e4b2aaedbd7803dd0726216811c4",
    "ee.json": "09ef0454b9ec45a751a7cb778163c76846795da4006270d9e0ca9b98dad5e8bc",
}


def file_hash(path):
    with path.open("rb") as stream:
        return sha256_file(stream)


def sha256_file(stream):
    checksum = sha256()
    for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
        checksum.update(block)
    return checksum.hexdigest()


def native(value):
    # Decimal -> binary64 использует корректное округление, включая значения у порога.
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: native(item) for key, item in value.items()}
    if isinstance(value, list):
        return [native(item) for item in value]
    return value


def catalog_fields(path):
    # Один потоковый проход: игнорируем events и timings, не строя объекты истории.
    targets = {
        "identity",
        "fingerprints",
        "documents",
        "generation",
        "status",
        "state.versions",
        "state.edges",
        "state.queue",
        "state.nesting_rejected",
        "state.concepts.item",
    }
    result = {"state.concepts": []}
    builder = None
    depth = 0
    active = None
    with path.open("rb") as stream:
        for prefix, event, value in ijson.parse(stream):
            if builder is None:
                if prefix not in targets or event in ("end_map", "end_array", "map_key"):
                    continue
                builder, active = ijson.common.ObjectBuilder(), prefix
            builder.event(event, value)
            depth += int(event in ("start_map", "start_array")) - int(
                event in ("end_map", "end_array")
            )
            if depth == 0:
                data = native(builder.value)
                if active == "state.concepts.item":
                    result["state.concepts"].append(dict(data, events=[]))
                else:
                    result[active] = data
                builder = None
    return result


class Corpus200:
    def __init__(self, research, index):
        research, index = Path(research).resolve(), Path(index).resolve()
        graph = research / "artifacts/corpus200_production_shared_concepts_v2"
        gen = graph / "generations" / REQUEST
        self.paths = {
            "documents.jsonl": research / "data/corpus200/documents.jsonl",
            "CURRENT.json": graph / "CURRENT.json",
            **{
                name: index / name
                for name in ("corpus.json", "baseline-index.json", "embedding.json", "graph.json")
            },
            **{
                name: gen / name
                for name in (
                    "payload.json",
                    "verification.json",
                    "inputs.json",
                    "source.json",
                    "entities.json",
                )
            },
            **{
                name: gen / "catalog" / name
                for name in ("catalog.json", "memberships.json", "ee.json")
            },
        }

    def check_hashes(self):
        for name, expected in tqdm(HASHES.items(), desc="Source SHA256", unit="file"):
            if file_hash(self.paths[name]) != expected:
                raise ValueError(f"Frozen file hash mismatch: {name}")

    def graph_rows(self, kind):
        with self.paths["payload.json"].open("rb") as stream:
            for key, row in ijson.kvitems(stream, kind):
                row = native(row)
                props = row["properties"]
                if (
                    props["key"] != key
                    or props["namespace"] != NAMESPACE
                    or props["fingerprint"] != FINGERPRINT
                ):
                    raise ValueError("Frozen graph identity mismatch")
                yield row

    def load(self):
        self.check_hashes()
        started = perf_counter()
        documents = [
            json.loads(line)
            for line in self.paths["documents.jsonl"].read_text(encoding="utf-8").splitlines()
        ]
        corpus = json.loads(self.paths["corpus.json"].read_text(encoding="utf-8"))["payload"]
        if documents != corpus["documents"] or len(documents) != 200:
            raise ValueError("Corpus mirror differs")
        index = json.loads(self.paths["baseline-index.json"].read_text(encoding="utf-8"))["payload"]
        dense_recipe = digest(index["recipe"])
        by_doc = {row["document_id"]: row for row in documents}
        for doc in documents:
            normalized(doc, dense_recipe)
        chunks = list(zip(index["chunks"], index["vectors"], strict=True))
        if (
            len(chunks) != 271
            or len({c["id"] for c, _ in chunks}) != 271
            or {c["document_id"] for c, _ in chunks} != by_doc.keys()
        ):
            raise ValueError("Frozen chunks count or mapping mismatch")
        for chunk, vector in chunks:
            validate_chunk(chunk, by_doc[chunk["document_id"]])
            pack_vectors(vector, (384,))
        with self.paths["entities.json"].open("rb") as stream:
            entities = [
                Entity.create(**native(row))
                for row in tqdm(
                    ijson.items(stream, "entities.item"),
                    total=8425,
                    desc="Entity profiles",
                    unit="entity",
                )
            ]
        by_entity = {entity.entity_id: entity for entity in entities}
        for entity in entities:
            check_profile(entity, by_doc[entity.document_id])
        fields = catalog_fields(self.paths["catalog.json"])
        if (
            len(by_entity) != 8425
            or fields["generation"] != SOURCE_GENERATION
            or fields["status"] != "complete"
            or fields["fingerprints"] != {key: e.fingerprint for key, e in by_entity.items()}
            or any(
                by_doc[key]["revision_id"] != revision
                for key, revision in fields["documents"].items()
            )
        ):
            raise ValueError("Frozen catalog identity differs")
        identity = fields["identity"]
        identity = dict(
            config=identity["config"],
            config_hash=identity["config_hash"],
            namespace=identity["namespace"],
            recipe_hash=digest(identity["input"]["recipe"]),
            threads=identity["ee_blas_threads"],
            dense_recipe=dense_recipe,
            graph_namespace=NAMESPACE,
            graph_fingerprint=FINGERPRINT,
            source_generation=SOURCE_GENERATION,
            source_commit=SOURCE_COMMIT,
            source_hashes=HASHES,
            entity_recipe=identity["input"]["recipe"],
            dense_recipe_description=index["recipe"],
        )
        state = {key[6:]: value for key, value in fields.items() if key.startswith("state.")}
        catalog = restore(entities, identity, state)
        if digest(mathematical_state(catalog.snapshot())) != digest(mathematical_state(state)):
            raise ValueError("Restored catalog differs")
        self.verify_graph(by_doc, by_entity, catalog)
        return (
            documents,
            chunks,
            catalog,
            identity,
            {
                "math_digest": math_digest(catalog),
                "graph_digest": GRAPH_DIGEST,
                "counts": COUNTS,
                "corpus_digest": corpus_digest(documents, chunks, dense_recipe),
                "source_load_seconds": perf_counter() - started,
            },
        )

    def verify_graph(self, documents, entities, catalog):
        labels, counts = {}, Counter()
        concept_nodes, memberships = [], []
        checksum = sha256()
        for kind in ("nodes", "edges"):
            seen = set()
            for row in tqdm(self.graph_rows(kind), desc="Frozen graph " + kind, unit="row"):
                p = row["properties"]
                key = p["key"]
                if key in seen:
                    raise ValueError("Duplicate graph key")
                seen.add(key)
                if kind == "nodes":
                    label = row["label"]
                    labels[key] = label
                    if label == "RELEXDocument":
                        doc = documents[p["document_id"]]
                        if any(p[k] != doc[k] for k in ("text", "revision_id", "text_sha256")):
                            raise ValueError("Graph document mismatch")
                    elif label == "RELEXEntity":
                        if p["document_id"] != entities[p["entity_id"]].document_id:
                            raise ValueError("Graph entity mismatch")
                    elif label == "RELEXConcept":
                        concept_nodes.append(row)
                    counts[label] += 1
                else:
                    label = row["type"]
                    if (labels.get(row["head"]), labels.get(row["tail"])) != DIRECTIONS[label]:
                        raise ValueError("Invalid graph direction")
                    if label == "HAS_SHARED_CONCEPT":
                        memberships.append(row)
                    elif label == "RELEX_REL" and p["factual"] is not True:
                        raise ValueError("Invalid factual edge")
                    counts[label] += 1
                checksum.update((dumps(row) + "\n").encode("utf-8"))
        if dict(counts) != COUNTS or checksum.hexdigest() != GRAPH_DIGEST:
            raise ValueError("Frozen graph readback digest differs")
        records = concept_records(concept_nodes, memberships, entities, catalog.config_hash)
        expected = mathematical_state(catalog.snapshot())["concepts"]
        if digest(records) != digest(expected):
            raise ValueError("Graph does not reconstruct the catalog")
