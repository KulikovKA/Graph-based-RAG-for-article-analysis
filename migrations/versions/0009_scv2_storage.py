"""Добавить состояние и журнал Shared Concepts V2."""

from alembic import op

revision = "0009_scv2_storage"
down_revision = "0008_external_consents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE scv2_documents (
    source_id TEXT NOT NULL,
    document_id UUID NOT NULL,
    revision_id UUID NOT NULL,
    source_revision TEXT NOT NULL,
    text_hash VARCHAR(64) NOT NULL,
    PRIMARY KEY (source_id),
    UNIQUE (document_id),
    FOREIGN KEY(document_id) REFERENCES source_documents (id),
    UNIQUE (revision_id),
    FOREIGN KEY(revision_id, document_id) REFERENCES document_revisions (id, document_id)
)
    """)
    op.execute("""
CREATE TABLE scv2_chunks (
    source_id TEXT NOT NULL,
    chunk_id UUID NOT NULL,
    source_document_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    recipe_hash VARCHAR(64) NOT NULL,
    vector BYTEA NOT NULL,
    introduced_generation UUID NOT NULL,
    PRIMARY KEY (source_id),
    CONSTRAINT ck_scv2_chunk_fp64 CHECK (octet_length(vector) = 3072),
    CONSTRAINT ck_scv2_chunk_position CHECK (position >= 0),
    UNIQUE (chunk_id),
    FOREIGN KEY(chunk_id) REFERENCES evidence_chunks (id),
    FOREIGN KEY(source_document_id) REFERENCES scv2_documents (source_id),
    UNIQUE (position)
)
    """)
    op.execute("""
CREATE TABLE scv2_entity_state (
    entity_id TEXT NOT NULL,
    revision_id UUID NOT NULL,
    recipe_hash VARCHAR(64) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    profile TEXT NOT NULL,
    windows TEXT NOT NULL,
    vectors BYTEA NOT NULL,
    introduced_generation UUID NOT NULL,
    PRIMARY KEY (entity_id),
    CONSTRAINT ck_scv2_entity_fp64 CHECK (octet_length(vectors) = 6144),
    FOREIGN KEY(revision_id) REFERENCES document_revisions (id)
)
    """)
    op.execute("CREATE INDEX ix_scv2_entity_state_revision_id ON scv2_entity_state (revision_id)")
    op.execute("""
CREATE TABLE scv2_ee_edges (
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    PRIMARY KEY (a, b),
    CONSTRAINT ck_scv2_ee_canonical CHECK (a < b),
    FOREIGN KEY(a) REFERENCES scv2_entity_state (entity_id),
    FOREIGN KEY(b) REFERENCES scv2_entity_state (entity_id)
)
    """)
    op.execute("""
CREATE TABLE scv2_concept_versions (
    concept_id TEXT NOT NULL,
    version BIGINT NOT NULL,
    PRIMARY KEY (concept_id),
    CONSTRAINT ck_scv2_concept_version CHECK (version > 0)
)
    """)
    op.execute("""
CREATE TABLE scv2_pending_candidates (
    kind VARCHAR(16) NOT NULL,
    position INTEGER NOT NULL,
    entry TEXT NOT NULL,
    dependencies JSONB NOT NULL,
    PRIMARY KEY (kind, position),
    CONSTRAINT ck_scv2_candidate CHECK (kind IN ('queue','nesting') AND position >= 0)
)
    """)
    op.execute("""
CREATE TABLE scv2_update_ledger (
    id UUID NOT NULL,
    parent_id UUID,
    request_hash VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    manifest JSONB NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_scv2_ledger_status CHECK (status IN ('pending','verified','abandoned')),
    FOREIGN KEY(parent_id) REFERENCES index_generations (id),
    UNIQUE (request_hash)
)
    """)
    op.execute("""
CREATE TABLE scv2_generation (
    id SERIAL NOT NULL,
    identity JSONB NOT NULL,
    current_id UUID,
    pending_id UUID,
    PRIMARY KEY (id),
    CONSTRAINT ck_scv2_generation_singleton CHECK (id = 1),
    CONSTRAINT ck_scv2_generation_state CHECK (pending_id IS NOT NULL OR current_id IS NOT NULL),
    FOREIGN KEY(current_id) REFERENCES index_generations (id),
    FOREIGN KEY(pending_id) REFERENCES scv2_update_ledger (id) DEFERRABLE INITIALLY DEFERRED
)
    """)
    op.execute("""
CREATE TABLE scv2_graph_patch (
    update_id UUID NOT NULL,
    kind VARCHAR(16) NOT NULL,
    key TEXT NOT NULL,
    row TEXT NOT NULL,
    PRIMARY KEY (update_id, kind, key),
    CONSTRAINT ck_scv2_patch_kind CHECK (kind IN ('nodes','edges','delete_nodes','delete_edges')),
    FOREIGN KEY(update_id) REFERENCES scv2_update_ledger (id)
)
    """)


def downgrade() -> None:
    op.drop_table("scv2_graph_patch")
    op.drop_table("scv2_generation")
    op.drop_table("scv2_update_ledger")
    op.drop_table("scv2_pending_candidates")
    op.drop_table("scv2_concept_versions")
    op.drop_table("scv2_ee_edges")
    op.drop_table("scv2_entity_state")
    op.drop_table("scv2_chunks")
    op.drop_table("scv2_documents")
