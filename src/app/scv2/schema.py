"""Таблицы SCV2; существующие FK и публичный IndexCatalog переиспользуются."""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.storage.models import Base

metadata = Base.metadata
entity = Table(
    "scv2_entity_state",
    metadata,
    Column("entity_id", Text, primary_key=True),
    Column("revision_id", Uuid, ForeignKey("document_revisions.id"), nullable=False, index=True),
    Column("recipe_hash", String(64), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("profile", Text, nullable=False),
    Column("windows", Text, nullable=False),
    Column("vectors", LargeBinary, nullable=False),
    Column("introduced_generation", Uuid, nullable=False),
    CheckConstraint("octet_length(vectors) = 6144", name="ck_scv2_entity_fp64"),
)
document = Table(
    "scv2_documents",
    metadata,
    Column("source_id", Text, primary_key=True),
    Column("document_id", Uuid, ForeignKey("source_documents.id"), nullable=False, unique=True),
    Column("revision_id", Uuid, nullable=False, unique=True),
    Column("source_revision", Text, nullable=False),
    Column("text_hash", String(64), nullable=False),
)
# Соответствие двух FK проверяется непосредственно при импорте и чтении.
document.append_constraint(
    ForeignKeyConstraint(
        ["revision_id", "document_id"],
        ["document_revisions.id", "document_revisions.document_id"],
    )
)
chunk = Table(
    "scv2_chunks",
    metadata,
    Column("source_id", Text, primary_key=True),
    Column("chunk_id", Uuid, ForeignKey("evidence_chunks.id"), nullable=False, unique=True),
    Column("source_document_id", Text, ForeignKey("scv2_documents.source_id"), nullable=False),
    Column("position", Integer, nullable=False, unique=True),
    Column("recipe_hash", String(64), nullable=False),
    Column("vector", LargeBinary, nullable=False),
    Column("introduced_generation", Uuid, nullable=False),
    CheckConstraint("octet_length(vector) = 3072", name="ck_scv2_chunk_fp64"),
    CheckConstraint("position >= 0", name="ck_scv2_chunk_position"),
)
ee = Table(
    "scv2_ee_edges",
    metadata,
    Column("a", Text, ForeignKey("scv2_entity_state.entity_id"), primary_key=True),
    Column("b", Text, ForeignKey("scv2_entity_state.entity_id"), primary_key=True),
    CheckConstraint("a < b", name="ck_scv2_ee_canonical"),
)
version = Table(
    "scv2_concept_versions",
    metadata,
    Column("concept_id", Text, primary_key=True),
    Column("version", BigInteger, nullable=False),
    CheckConstraint("version > 0", name="ck_scv2_concept_version"),
)
candidate = Table(
    "scv2_pending_candidates",
    metadata,
    Column("kind", String(16), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("entry", Text, nullable=False),
    Column("dependencies", JSONB, nullable=False),
    CheckConstraint("kind IN ('queue','nesting') AND position >= 0", name="ck_scv2_candidate"),
)
generation = Table(
    "scv2_generation",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("identity", JSONB, nullable=False),
    Column("current_id", Uuid, ForeignKey("index_generations.id"), nullable=True),
    Column(
        "pending_id",
        Uuid,
        ForeignKey("scv2_update_ledger.id", deferrable=True, initially="DEFERRED"),
        nullable=True,
    ),
    CheckConstraint("id = 1", name="ck_scv2_generation_singleton"),
    CheckConstraint(
        "pending_id IS NOT NULL OR current_id IS NOT NULL", name="ck_scv2_generation_state"
    ),
)
ledger = Table(
    "scv2_update_ledger",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("parent_id", Uuid, ForeignKey("index_generations.id"), nullable=True),
    Column("request_hash", String(64), nullable=False, unique=True),
    Column("status", String(16), nullable=False),
    Column("manifest", JSONB, nullable=False),
    CheckConstraint("status IN ('pending','verified','abandoned')", name="ck_scv2_ledger_status"),
)
patch = Table(
    "scv2_graph_patch",
    metadata,
    Column("update_id", Uuid, ForeignKey("scv2_update_ledger.id"), primary_key=True),
    Column("kind", String(16), primary_key=True),
    Column("key", Text, primary_key=True),
    Column("row", Text, nullable=False),
    CheckConstraint(
        "kind IN ('nodes','edges','delete_nodes','delete_edges')", name="ck_scv2_patch_kind"
    ),
)
TABLES = (document, chunk, entity, ee, version, candidate, ledger, generation, patch)
