"""Графовая проекция и пакетные изменения в отдельной MAIN Neo4j."""

import json
import re
import unicodedata
from collections import Counter, defaultdict
from hashlib import sha256
from heapq import merge

from tqdm import tqdm

from .kernel import digest

LABELS = ("RELEXDocument", "RELEXEntity", "RELEXConcept")
DIRECTIONS = {
    "RELEX_MENTIONS": ("RELEXDocument", "RELEXEntity"),
    "RELEX_REL": ("RELEXEntity", "RELEXEntity"),
    "HAS_SHARED_CONCEPT": ("RELEXEntity", "RELEXConcept"),
}
NONFACTUAL = dict(factual=False, identity=False, fact_inheritance_allowed=False)


def dumps(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)


def class_form(text):
    words = re.findall(
        r"[a-z0-9]+(?:-[a-z0-9]+)*", " ".join(unicodedata.normalize("NFC", text).casefold().split())
    )
    if words and words[-1] in {"population", "populations"}:
        words.pop()

    def singular(word):
        if len(word) > 4 and word.endswith("ies"):
            return word[:-3] + "y"
        if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "is", "us")):
            return word[:-1]
        return word

    return " ".join(singular(word) for word in words)


def properties(data, key, identity):
    # Формат свойств совпадает с исходным graph payload.
    data = json.loads(dumps(data))
    result = {"source_json": dumps(data)}
    for name, value in data.items():
        if (
            isinstance(value, dict)
            or isinstance(value, list)
            and any(isinstance(v, dict | list) for v in value)
        ):
            result[name + "_json"] = dumps(value)
        elif value is not None:
            result[name] = value
    return result | dict(
        key=key, namespace=identity["graph_namespace"], fingerprint=identity["graph_fingerprint"]
    )


def concept_rows(concept, catalog, identity, generation):
    ns = identity["graph_namespace"]
    cid = concept.concept_id
    key = ns + ":" + cid
    data = dict(
        concept_id=cid,
        name=concept.name,
        normalized_name=class_form(concept.name),
        version=concept.version,
        member_ids=concept.members,
        member_count=len(concept.members),
        document_ids=concept.documents,
        member_fingerprint=digest(concept.members),
        representative_entity_id=concept.representative,
        name_centroid=concept.centroids[0].tolist(),
        context_centroid=concept.centroids[1].tolist(),
        name_vector_sum=concept.sums[0],
        context_vector_sum=concept.sums[1],
        seed_ids=concept.seeds,
        generation=generation,
        config_hash=catalog.config_hash,
        **NONFACTUAL,
    )
    node = dict(label="RELEXConcept", properties=properties(data, key, identity))
    edges = {}
    for member, scores in zip(concept.members, concept.scores, strict=True):
        entity = catalog.entities[member]
        mid = "scv2-membership:" + digest([member, cid])
        mkey = ns + ":" + mid
        row = dict(
            relation="HAS_SHARED_CONCEPT",
            entity_id=member,
            concept_id=cid,
            concept_version=concept.version,
            scores=dict(name=scores[0], context=scores[1]),
            profile_fingerprint=entity.fingerprint,
            evidence=entity.profile["evidence"],
            generation=generation,
            config_hash=catalog.config_hash,
            membership_id=mid,
            document_id=entity.document_id,
            name_similarity=scores[0],
            context_similarity=scores[1],
            representative_source="shared_concepts_v2",
            head_id=member,
            tail_id=cid,
            **NONFACTUAL,
        )
        edges[mkey] = dict(
            type="HAS_SHARED_CONCEPT",
            head=ns + ":" + member,
            tail=key,
            properties=properties(row, mkey, identity),
        )
    return node, edges


def concept_records(nodes, edges, entities, config_hash):
    memberships = defaultdict(dict)
    for edge in edges:
        p = edge["properties"]
        eid, cid = p["entity_id"], p["concept_id"]
        entity = entities[eid]
        if (
            eid in memberships[cid]
            or any(p.get(flag) is not False for flag in NONFACTUAL)
            or p["profile_fingerprint"] != entity.fingerprint
            or p["document_id"] != entity.document_id
            or p["config_hash"] != config_hash
            or json.loads(p["evidence_json"]) != entity.profile["evidence"]
            or edge["head"] != p["namespace"] + ":" + eid
            or edge["tail"] != p["namespace"] + ":" + cid
            or p["key"] != p["namespace"] + ":scv2-membership:" + digest([eid, cid])
            or json.loads(p["scores_json"])
            != {
                "name": p["name_similarity"],
                "context": p["context_similarity"],
            }
        ):
            raise ValueError("Invalid graph membership")
        memberships[cid][eid] = p
    records = []
    for node in nodes:
        p = node["properties"]
        cid = p["concept_id"]
        members = p["member_ids"]
        rows = memberships.pop(cid)
        count = p["member_count"]
        if (
            set(rows) != set(members)
            or any(row["concept_version"] != p["version"] for row in rows.values())
            or p["config_hash"] != config_hash
            or count != len(members)
            or p["member_fingerprint"] != digest(members)
            or p["key"] != p["namespace"] + ":" + cid
            or any(p.get(flag) is not False for flag in NONFACTUAL)
            or any(
                p[ch + "_centroid"] != [v / count for v in p[ch + "_vector_sum"]]
                for ch in ("name", "context")
            )
        ):
            raise ValueError("Invalid concept projection")
        records.append(
            dict(
                concept_id=cid,
                version=p["version"],
                members=members,
                sums=[p["name_vector_sum"], p["context_vector_sum"]],
                documents=p["document_ids"],
                representative=p["representative_entity_id"],
                name=p["name"],
                scores=[
                    [rows[e]["name_similarity"], rows[e]["context_similarity"]] for e in members
                ],
                seeds=p["seed_ids"],
                events=[],
                member_count=count,
                member_fingerprint=p["member_fingerprint"],
            )
        )
    if memberships:
        raise ValueError("Dangling memberships")
    return sorted(records, key=lambda row: row["concept_id"])


def batches(rows, size=100):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


class GraphStore:
    def __init__(self, driver, database, namespace):
        self.driver = driver
        self.database = database
        self.namespace = namespace

    def rows(self, kind, *, concepts=False):
        if kind == "nodes":
            pattern = "(n:RELEXConcept)" if concepts else "(n)"
            query = (
                f"MATCH {pattern} RETURN labels(n) AS labels, "
                "properties(n) AS properties ORDER BY n.key"
            )
        elif kind == "edges":
            pattern = "[r:HAS_SHARED_CONCEPT]" if concepts else "[r]"
            query = (
                f"MATCH (h)-{pattern}->(t) RETURN type(r) AS type, h.key AS head,"
                "t.key AS tail, properties(r) AS properties ORDER BY r.key"
            )
        else:
            raise ValueError("Unknown graph kind")
        with self.driver.session(database=self.database, default_access_mode="READ") as session:
            for record in session.run(query):
                row = record.data()
                if "labels" in row:
                    labels = row.pop("labels")
                    if len(labels) != 1:
                        raise ValueError("Unexpected Neo4j labels")
                    row["label"] = labels[0]
                if row["properties"]["namespace"] != self.namespace:
                    raise ValueError("Foreign graph namespace")
                yield row

    def prepare(self):
        with self.driver.session(database=self.database) as session:
            for label in LABELS:
                session.run(
                    f"CREATE CONSTRAINT scv2_{label}_key IF NOT EXISTS "
                    f"FOR (n:{label}) REQUIRE n.key IS UNIQUE"
                ).consume()
            for kind in DIRECTIONS:
                session.run(
                    f"CREATE INDEX scv2_{kind}_key IF NOT EXISTS FOR ()-[r:{kind}]-() ON (r.key)"
                ).consume()

    def write(self, kind, rows):
        with self.driver.session(database=self.database) as session:
            for batch in tqdm(batches(rows), desc="Neo4j write " + kind, unit="batch"):
                groups = defaultdict(list)
                for row in batch:
                    if row["properties"]["namespace"] != self.namespace:
                        raise ValueError("Foreign graph namespace")
                    groups[row.get("label", row.get("type"))].append(row)
                for label, group in groups.items():
                    if kind == "nodes" and label in LABELS:
                        query = (
                            f"UNWIND $rows AS row MERGE (n:{label} {{key:row.properties.key}}) "
                            "SET n = row.properties RETURN count(n) AS n"
                        )
                    elif kind == "edges" and label in DIRECTIONS:
                        head, tail = DIRECTIONS[label]
                        query = (
                            f"UNWIND $rows AS row MATCH (h:{head} {{key:row.head}}),"
                            f"(t:{tail} {{key:row.tail}}) MERGE (h)-[r:{label} "
                            "{key:row.properties.key}]->(t) SET r = row.properties "
                            "RETURN count(r) AS n"
                        )
                    else:
                        raise ValueError("Unexpected graph row type")
                    if session.execute_write(
                        lambda tx, query=query, group=group: tx.run(query, rows=group).single(
                            strict=True
                        )["n"]
                    ) != len(group):
                        raise ValueError("Graph batch did not match endpoints")

    def remove(self, kind, keys):
        with self.driver.session(database=self.database) as session:
            for batch in batches(keys):
                query = (
                    "MATCH ()-[r:HAS_SHARED_CONCEPT]->() WHERE r.key IN $keys DELETE r"
                    if kind == "edges"
                    else "MATCH (n:RELEXConcept) WHERE n.key IN $keys DELETE n"
                )
                session.execute_write(
                    lambda tx, query=query, batch=batch: tx.run(query, keys=batch).consume()
                )

    def digest(self, patches=None):
        checksum = sha256()
        counts = Counter()
        for kind in ("nodes", "edges"):
            seen = set()
            changes = {} if patches is None else dict(patches.get(kind, {}))

            def existing(kind=kind, seen=seen, changes=changes):
                for row in self.rows(kind):
                    key = row["properties"]["key"]
                    if key in seen:
                        raise ValueError("Duplicate graph key")
                    seen.add(key)
                    if key in changes:
                        replacement = changes[key]
                        if row.get("label") not in (None, "RELEXConcept") or row.get(
                            "type"
                        ) not in (None, "HAS_SHARED_CONCEPT"):
                            raise ValueError("Delta cannot replace facts, documents or entities")
                        if replacement is not None and (
                            replacement.get("type") != row.get("type")
                            or replacement.get("label") != row.get("label")
                        ):
                            raise ValueError("Delta changes graph row type")
                    else:
                        yield key, row

            added = sorted((key, row) for key, row in changes.items() if row is not None)
            for _, row in tqdm(
                merge(existing(), added, key=lambda pair: pair[0]),
                desc="Graph digest " + kind,
                unit="row",
            ):
                counts[row.get("label", row.get("type"))] += 1
                checksum.update((dumps(row) + "\n").encode("utf-8"))
        return dict(counts), checksum.hexdigest()
