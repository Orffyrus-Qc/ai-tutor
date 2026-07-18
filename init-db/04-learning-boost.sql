-- Stronger long-term memory + fine-tune corpus tracking

CREATE TABLE IF NOT EXISTS conversation_summaries (
    id           BIGSERIAL PRIMARY KEY,
    learner_id   UUID REFERENCES learners(id) ON DELETE CASCADE,
    period_start TIMESTAMPTZ,
    period_end   TIMESTAMPTZ,
    summary      TEXT NOT NULL,
    topics       TEXT[] NOT NULL DEFAULT '{}',
    meta         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conv_sum_learner
    ON conversation_summaries (learner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS finetune_examples (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL, -- chat | knowledge | skill | correction
    system_text  TEXT,
    user_text    TEXT NOT NULL,
    assistant_text TEXT NOT NULL,
    quality      REAL DEFAULT 1.0,
    meta         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_finetune_created ON finetune_examples (created_at DESC);

CREATE TABLE IF NOT EXISTS skill_revisions (
    id           BIGSERIAL PRIMARY KEY,
    skill_name   TEXT NOT NULL,
    content      TEXT NOT NULL,
    reason       TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_skill_rev_name ON skill_revisions (skill_name, created_at DESC);
