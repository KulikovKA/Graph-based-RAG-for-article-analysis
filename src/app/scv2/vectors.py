"""Две коллекции Qdrant с неизменёнными исходными Float32 значениями."""

import httpx
import numpy as np
from tqdm import tqdm

from .graph import batches
from .kernel import DIMENSION

COLLECTIONS = {
    "chunks": "document_chunks_scv2_v1",
    "entities": "entity_embeddings_scv2_v1",
}


class VectorStore:
    def __init__(self, url, api_key=None):
        self.client = httpx.Client(
            base_url=url.rstrip("/"),
            timeout=120,
            headers={"api-key": api_key} if api_key else {},
        )

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()["result"]

    def prepare(self):
        spec = {"size": DIMENSION, "distance": "Dot"}
        for role, name in COLLECTIONS.items():
            vectors = spec if role == "chunks" else {"name": spec, "context": spec}
            if not self.request("GET", f"/collections/{name}/exists")["exists"]:
                self.request("PUT", f"/collections/{name}", json={"vectors": vectors})
            actual = self.request("GET", f"/collections/{name}")["config"]["params"]["vectors"]
            if role == "chunks":
                actual = {k: actual[k] for k in spec}
            else:
                actual = {key: {k: value[k] for k in spec} for key, value in actual.items()}
            if actual != vectors:
                raise ValueError("Incompatible Qdrant collection")

    def write(self, role, points):
        name = COLLECTIONS[role]
        for batch in tqdm(batches(points), desc="Qdrant " + role, unit="batch"):
            self.request("PUT", f"/collections/{name}/points?wait=true", json={"points": batch})

    def verify(self, role, points):
        name = COLLECTIONS[role]
        count = 0

        def same(a, b):
            return np.array_equal(np.asarray(a, dtype="<f4"), np.asarray(b, dtype="<f4"))

        for batch in tqdm(batches(points), desc="Qdrant " + role, unit="batch"):
            rows = self.request(
                "POST",
                f"/collections/{name}/points",
                json={
                    "ids": [p["id"] for p in batch],
                    "with_payload": True,
                    "with_vector": True,
                },
            )
            by_id = {str(row["id"]): row for row in rows}
            if len(by_id) != len(batch):
                raise ValueError("Missing or repeated Qdrant points")
            for point in batch:
                read = by_id[point["id"]]
                if read["payload"] != point["payload"]:
                    raise ValueError("Qdrant payload mismatch")
                expected, actual = point["vector"], read["vector"]
                matched = (
                    same(expected, actual)
                    if role == "chunks"
                    else set(expected) == set(actual)
                    and all(same(v, actual[k]) for k, v in expected.items())
                )
                if not matched:
                    raise ValueError("Qdrant vector mismatch")
            count += len(batch)
        if (
            self.request("POST", f"/collections/{name}/points/count", json={"exact": True})["count"]
            != count
        ):
            raise ValueError("Unexpected Qdrant points")
        return count
