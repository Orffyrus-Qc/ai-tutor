-- Personal tutor schema (runs against POSTGRES_DB=tutor)

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TABLE IF NOT EXISTS learners (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    discord_user_id TEXT UNIQUE,
    display_name    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS learner_profile (
    learner_id      UUID PRIMARY KEY REFERENCES learners(id) ON DELETE CASCADE,
    level           TEXT DEFAULT 'beginner',
    preferences     JSONB NOT NULL DEFAULT '{}'::jsonb,
    weak_topics     TEXT[] NOT NULL DEFAULT '{}',
    mastered_topics TEXT[] NOT NULL DEFAULT '{}',
    notes           TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id           BIGSERIAL PRIMARY KEY,
    learner_id   UUID REFERENCES learners(id) ON DELETE CASCADE,
    session_id   TEXT,
    role         TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool')),
    content      TEXT NOT NULL,
    meta         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_chat_learner_created
    ON chat_messages (learner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS learning_log (
    id           BIGSERIAL PRIMARY KEY,
    learner_id   UUID REFERENCES learners(id) ON DELETE CASCADE,
    topic        TEXT NOT NULL,
    event_type   TEXT NOT NULL, -- practiced | mastered | struggled | asked
    detail       TEXT,
    meta         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_learning_log_learner
    ON learning_log (learner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS personal_facts (
    id           BIGSERIAL PRIMARY KEY,
    learner_id   UUID REFERENCES learners(id) ON DELETE CASCADE,
    fact         TEXT NOT NULL,
    category     TEXT DEFAULT 'general',
    source       TEXT DEFAULT 'chat',
    active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_personal_facts_learner
    ON personal_facts (learner_id) WHERE active;
