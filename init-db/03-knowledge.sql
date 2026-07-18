-- Private knowledge base grown during idle time (TechCrafters curriculum)

CREATE TABLE IF NOT EXISTS knowledge_entries (
    id           BIGSERIAL PRIMARY KEY,
    subject      TEXT NOT NULL,
    title        TEXT NOT NULL,
    summary      TEXT NOT NULL,
    content      TEXT NOT NULL,
    sources      JSONB NOT NULL DEFAULT '[]'::jsonb,
    tags         TEXT[] NOT NULL DEFAULT '{}',
    grown_by     TEXT NOT NULL DEFAULT 'idle-grower',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_subject ON knowledge_entries (subject);
CREATE INDEX IF NOT EXISTS idx_knowledge_created ON knowledge_entries (created_at DESC);

CREATE TABLE IF NOT EXISTS knowledge_grow_log (
    id           BIGSERIAL PRIMARY KEY,
    subject      TEXT NOT NULL,
    title        TEXT,
    status       TEXT NOT NULL, -- started | ok | skipped | error
    detail       TEXT,
    cpu_pct      REAL,
    gpu_pct      REAL,
    entry_id     BIGINT REFERENCES knowledge_entries(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_grow_log_created ON knowledge_grow_log (created_at DESC);
