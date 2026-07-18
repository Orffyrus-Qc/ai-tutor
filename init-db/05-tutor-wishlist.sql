-- Advanced personalization, follow-ups, emotional context (Tutor wishlist)

ALTER TABLE learner_profile
  ADD COLUMN IF NOT EXISTS interests TEXT[] NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS language TEXT DEFAULT 'auto',
  ADD COLUMN IF NOT EXISTS teaching_style TEXT DEFAULT 'balanced',
  ADD COLUMN IF NOT EXISTS last_mood TEXT,
  ADD COLUMN IF NOT EXISTS pending_exercises JSONB NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS last_checkin_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS pending_exercises (
    id           BIGSERIAL PRIMARY KEY,
    learner_id   UUID REFERENCES learners(id) ON DELETE CASCADE,
    topic        TEXT NOT NULL,
    exercise     TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open', -- open | done | skipped
    due_hint     TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pending_ex_learner
    ON pending_exercises (learner_id, status, created_at DESC);
