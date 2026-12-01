from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

PROFILE_SHA256 = "9f8fbf55127219d622ad552e4756ed14b6a8ab9c8a9a368b3e6495e5adeb2c05"


class SharedConceptsIdentity(BaseModel):
    namespace: str
    generation: str
    catalog_sha256: str
    graph_fingerprint: str
    profile_sha256: str = PROFILE_SHA256


class SharedConceptsEdge(BaseModel):
    key: str
    kind: Literal["RELEX_REL", "HAS_SHARED_CONCEPT"]
    namespace: str
    source: str
    target: str
    relation_type: str | None
    traversed_reverse: bool
    document_id: str | None


class SharedConceptsEvidence(BaseModel):
    path_edge_key: str
    source_triple_id: str
    source_head_id: str
    source_tail_id: str
    document_id: str
    revision_id: str
    text_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_url: str | None
    title: str | None
    window_id: str
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    text: str

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.end <= self.start or len(self.text) != self.end - self.start:
            raise ValueError("Invalid evidence offsets")
        return self


class SharedConceptsPath(BaseModel):
    path_id: str
    rank: int = Field(ge=1, le=5, strict=True)
    score: float = Field(allow_inf_nan=False)
    seed_key: str
    node_keys: list[str]
    document_ids: list[str]
    edges: list[SharedConceptsEdge]
    evidence: list[SharedConceptsEvidence]

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if not self.edges or len(self.node_keys) != len(self.edges) + 1:
            raise ValueError("Invalid path structure")
        if self.seed_key != self.node_keys[0]:
            raise ValueError("Invalid path seed")
        for index, edge in enumerate(self.edges):
            nodes = (
                (edge.target, edge.source) if edge.traversed_reverse else (edge.source, edge.target)
            )
            if nodes != tuple(self.node_keys[index : index + 2]):
                raise ValueError("Disconnected path")
        factual = {edge.key: edge for edge in self.edges if edge.kind == "RELEX_REL"}
        if not self.evidence or any(
            item.path_edge_key not in factual
            or factual[item.path_edge_key].document_id != item.document_id
            or item.document_id not in self.document_ids
            for item in self.evidence
        ):
            raise ValueError("Invalid path evidence")
        return self


class SharedConceptsResult(BaseModel):
    identity: SharedConceptsIdentity
    paths: list[SharedConceptsPath]
    truncated: bool

    @model_validator(mode="after")
    def validate_paths(self) -> Self:
        if len(self.paths) > 5 or any(
            path.rank != rank
            or any(edge.namespace != self.identity.namespace for edge in path.edges)
            for rank, path in enumerate(self.paths, 1)
        ):
            raise ValueError("Invalid ranked paths")
        return self
