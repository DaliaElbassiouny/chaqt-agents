-- Acquisition pipeline: find experts → write to them → track replies/signups.

CREATE TABLE IF NOT EXISTS targets (
  id BIGSERIAL PRIMARY KEY,
  external_id TEXT,                           -- apollo id, or url hash
  source TEXT NOT NULL,                       -- 'apollo', 'topmate', 'superpeer', ...
  full_name TEXT,
  first_name TEXT,
  last_name TEXT,
  title TEXT,
  company TEXT,
  email TEXT,
  email_status TEXT,                          -- 'verified' / 'guessed' / 'unknown'
  linkedin_url TEXT,
  twitter_handle TEXT,
  country TEXT,
  city TEXT,
  tags TEXT[] DEFAULT '{}',                   -- 'coach','mentor','arabic','MENA','already_monetizes', ...
  bio TEXT,
  evidence JSONB,                             -- the raw hit, so we can inspect / retry
  fit_score SMALLINT CHECK (fit_score BETWEEN 1 AND 10),
  fit_reason TEXT,
  status TEXT NOT NULL DEFAULT 'new'
    CHECK (status IN ('new','drafted','sent','replied','signed_up','rejected','suppressed')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_touched_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_targets_dedup ON targets (lower(email)) WHERE email IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_targets_status ON targets (status, created_at DESC);


CREATE TABLE IF NOT EXISTS outreach_drafts (
  id BIGSERIAL PRIMARY KEY,
  target_id BIGINT NOT NULL REFERENCES targets (id) ON DELETE CASCADE,
  channel TEXT NOT NULL CHECK (channel IN ('email','linkedin','twitter')),
  subject TEXT,
  body TEXT NOT NULL,
  rationale TEXT,                             -- why this message for this target
  model TEXT,
  cost_usd NUMERIC(10, 6),
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','approved','rejected','sent','failed')),
  approved_by TEXT,
  approved_at TIMESTAMPTZ,
  rejected_reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  sent_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON outreach_drafts (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_drafts_target ON outreach_drafts (target_id);


CREATE TABLE IF NOT EXISTS outreach_sent (
  id BIGSERIAL PRIMARY KEY,
  draft_id BIGINT NOT NULL REFERENCES outreach_drafts (id) ON DELETE CASCADE,
  target_id BIGINT NOT NULL REFERENCES targets (id) ON DELETE CASCADE,
  provider_message_id TEXT,                   -- Resend / LinkedIn message id
  channel TEXT NOT NULL,
  sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  delivered_at TIMESTAMPTZ,
  opened_at TIMESTAMPTZ,
  clicked_at TIMESTAMPTZ,
  replied_at TIMESTAMPTZ,
  bounced BOOLEAN DEFAULT FALSE,
  complained BOOLEAN DEFAULT FALSE,
  signup_user_id TEXT                         -- if we can attribute a CHAQT signup back
);
CREATE INDEX IF NOT EXISTS idx_sent_at ON outreach_sent (sent_at DESC);


-- Content Factory outputs (future wiring to social scheduling)
CREATE TABLE IF NOT EXISTS content_drafts (
  id BIGSERIAL PRIMARY KEY,
  kind TEXT NOT NULL,                         -- 'twitter','linkedin','instagram','blog'
  title TEXT,
  body TEXT NOT NULL,
  hook TEXT,                                  -- what makes this grab
  rationale TEXT,
  tags TEXT[] DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','approved','rejected','posted','archived')),
  approved_by TEXT,
  approved_at TIMESTAMPTZ,
  posted_at TIMESTAMPTZ,
  model TEXT,
  cost_usd NUMERIC(10, 6),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_content_status ON content_drafts (status, created_at DESC);


-- Suppression list (anyone who said "don't contact me")
CREATE TABLE IF NOT EXISTS suppressions (
  email TEXT PRIMARY KEY,
  reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
