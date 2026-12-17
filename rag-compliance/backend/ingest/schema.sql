CREATE EXTENSION IF NOT EXISTS vector;

-- 1. DOCUMENTS (Bitemporal) ----------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    document_id             TEXT PRIMARY KEY,
    regulator               TEXT NOT NULL CHECK (regulator IN ('RBI','SEBI')),
    circular_no             TEXT,
    title                   TEXT,
    doc_type                TEXT CHECK (doc_type IN ('circular','master_direction','master_circular','notification')),
    issue_date              DATE,
    effective_date          DATE,
    effective_from          DATE,
    effective_to            DATE,
    effective_date_inferred BOOLEAN DEFAULT FALSE,
    date_confidence         REAL,
    lineage_id              TEXT,
    status                  TEXT NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active','superseded','withdrawn')),
    superseded_by           TEXT REFERENCES documents(document_id),
    source_url              TEXT,
    content_hash            TEXT,
    parse_ok                BOOLEAN DEFAULT TRUE,
    meta_confidence         REAL,
    meta_verified           BOOLEAN DEFAULT FALSE,
    retrieved_at            TIMESTAMPTZ DEFAULT now()
);

-- Idempotent migrations for existing volumes
ALTER TABLE documents ADD COLUMN IF NOT EXISTS effective_from DATE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS effective_to DATE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS effective_date_inferred BOOLEAN DEFAULT FALSE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS date_confidence REAL;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS lineage_id TEXT;

CREATE INDEX IF NOT EXISTS idx_documents_status    ON documents (status);
CREATE INDEX IF NOT EXISTS idx_documents_date      ON documents (issue_date);
CREATE INDEX IF NOT EXISTS idx_documents_effective ON documents (effective_from, effective_to);
CREATE INDEX IF NOT EXISTS idx_documents_lineage   ON documents (lineage_id);

-- 2. SUPERSESSIONS -------------------------------------------------------
CREATE TABLE IF NOT EXISTS supersessions (
    id            BIGSERIAL PRIMARY KEY,
    new_doc_id    TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    old_doc_id    TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    relation      TEXT NOT NULL CHECK (relation IN ('supersedes','withdraws','amends')),
    evidence_text TEXT,
    confidence    REAL,
    verified      BOOLEAN DEFAULT FALSE,
    UNIQUE (new_doc_id, old_doc_id, relation),
    CHECK (new_doc_id <> old_doc_id)
);
CREATE INDEX IF NOT EXISTS idx_supers_old ON supersessions (old_doc_id);
CREATE INDEX IF NOT EXISTS idx_supers_new ON supersessions (new_doc_id);

-- 3. CHUNKS --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunks (
    id           BIGSERIAL PRIMARY KEY,
    document_id  TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    chunk_index  INT  NOT NULL,
    section      TEXT,
    text         TEXT NOT NULL,
    token_count  INT,
    embed_model  TEXT NOT NULL,
    embedding    vector(384) NOT NULL,
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    UNIQUE (document_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc  ON chunks (document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS idx_chunks_tsv  ON chunks USING gin (tsv);

-- 4. CLAUSE CHANGES (F2 Change Diff) -------------------------------------
CREATE TABLE IF NOT EXISTS clause_changes (
    id           BIGSERIAL PRIMARY KEY,
    lineage_id   TEXT,
    old_doc_id   TEXT REFERENCES documents(document_id) ON DELETE CASCADE,
    new_doc_id   TEXT REFERENCES documents(document_id) ON DELETE CASCADE,
    old_chunk_id BIGINT REFERENCES chunks(id) ON DELETE SET NULL,
    new_chunk_id BIGINT REFERENCES chunks(id) ON DELETE SET NULL,
    change_type  TEXT NOT NULL CHECK (change_type IN ('added','removed','modified','unchanged')),
    similarity   REAL,
    old_values   TEXT[],
    new_values   TEXT[],
    summary      TEXT,
    verified     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_clause_changes_lineage ON clause_changes (lineage_id);
CREATE INDEX IF NOT EXISTS idx_clause_changes_pair    ON clause_changes (old_doc_id, new_doc_id);

-- 5. OBLIGATIONS (F3 Structured Extraction) ------------------------------
CREATE TABLE IF NOT EXISTS obligations (
    id             BIGSERIAL PRIMARY KEY,
    chunk_id       BIGINT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    doc_id         TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    subject        TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('limit','threshold','deadline','reporting','prohibition')),
    value_text     TEXT NOT NULL,
    value_num      NUMERIC,
    unit           TEXT,
    applies_to     TEXT,
    condition      TEXT,
    effective_from DATE,
    verified       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ DEFAULT now(),
    UNIQUE (chunk_id, subject, value_text)
);
CREATE INDEX IF NOT EXISTS idx_obligations_doc      ON obligations (doc_id);
CREATE INDEX IF NOT EXISTS idx_obligations_verified ON obligations (verified);
CREATE INDEX IF NOT EXISTS idx_obligations_kind     ON obligations (kind);

-- 6. LOGGING & FEEDBACK --------------------------------------------------
CREATE TABLE IF NOT EXISTS query_log (
    id                  BIGSERIAL PRIMARY KEY,
    question            TEXT NOT NULL,
    historical          BOOLEAN NOT NULL DEFAULT FALSE,
    mode                TEXT NOT NULL DEFAULT 'current',
    as_of_date          DATE,
    chunk_ids           BIGINT[],
    best_sim            REAL,
    lexical_empty       BOOLEAN DEFAULT FALSE,
    refused             BOOLEAN,
    verification_status TEXT DEFAULT 'not_checked',
    unverified_figures  TEXT[],
    retrieval_ms        INT,
    ttft_ms             INT,
    total_ms            INT,
    answer              TEXT,
    created_at          TIMESTAMPTZ DEFAULT now()
);

ALTER TABLE query_log ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'current';
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS as_of_date DATE;
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS lexical_empty BOOLEAN DEFAULT FALSE;
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS verification_status TEXT DEFAULT 'not_checked';
ALTER TABLE query_log ADD COLUMN IF NOT EXISTS unverified_figures TEXT[];

CREATE TABLE IF NOT EXISTS feedback (
    id          BIGSERIAL PRIMARY KEY,
    query_id    BIGINT NOT NULL REFERENCES query_log(id) ON DELETE CASCADE,
    rating      SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
    comment     TEXT,
    created_at  TIMESTAMPTZ DEFAULT now()
);

-- 7. BITEMPORAL STATUS & LINEAGE RECOMPUTE -------------------------------
CREATE OR REPLACE FUNCTION recompute_status() RETURNS void AS $$
BEGIN
    -- Backfill effective_from from effective_date or issue_date when missing
    UPDATE documents
    SET effective_from = COALESCE(effective_from, effective_date, issue_date),
        effective_date = COALESCE(effective_date, effective_from, issue_date),
        status = 'active',
        superseded_by = NULL,
        effective_to = NULL;

    -- Close intervals and mark superseded / withdrawn from supersession edges
    UPDATE documents o
    SET status = CASE s.relation WHEN 'withdraws' THEN 'withdrawn' ELSE 'superseded' END,
        superseded_by = s.new_doc_id,
        effective_to = COALESCE(s.new_effective_from, s.new_issue_date)
    FROM (
        SELECT DISTINCT ON (s.old_doc_id)
            s.old_doc_id,
            s.new_doc_id,
            s.relation,
            n.effective_from AS new_effective_from,
            n.issue_date     AS new_issue_date
        FROM supersessions s
        JOIN documents n ON n.document_id = s.new_doc_id
        WHERE s.relation IN ('supersedes', 'withdraws')
        ORDER BY s.old_doc_id, COALESCE(n.effective_from, n.issue_date) DESC NULLS LAST
    ) s
    WHERE o.document_id = s.old_doc_id;

    -- Propagate lineage_id along supersession chains (root / earliest or shared group)
    WITH RECURSIVE chain AS (
        -- Roots: documents that do not supersede/amend/withdraw an older doc in the corpus
        SELECT d.document_id,
               COALESCE(d.lineage_id, d.document_id) AS root_lineage,
               0 AS depth
        FROM documents d
        WHERE NOT EXISTS (
            SELECT 1 FROM supersessions s WHERE s.new_doc_id = d.document_id
        )
        UNION ALL
        SELECT s.new_doc_id,
               c.root_lineage,
               c.depth + 1
        FROM supersessions s
        JOIN chain c ON c.document_id = s.old_doc_id
        WHERE c.depth < 20
    ),
    resolved AS (
        SELECT DISTINCT ON (document_id) document_id, root_lineage
        FROM chain
        ORDER BY document_id, depth DESC
    )
    UPDATE documents d
    SET lineage_id = COALESCE(r.root_lineage, d.lineage_id, d.document_id)
    FROM resolved r
    WHERE d.document_id = r.document_id;

    UPDATE documents
    SET lineage_id = document_id
    WHERE lineage_id IS NULL;
END;
$$ LANGUAGE plpgsql;
