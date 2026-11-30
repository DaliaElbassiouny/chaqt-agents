-- Core schema for CHAQT agents.

CREATE TABLE IF NOT EXISTS agent_runs (
  id BIGSERIAL PRIMARY KEY,
  agent_name TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
  model TEXT,
  input_tokens INT,
  output_tokens INT,
  cost_usd NUMERIC(10, 6),
  error TEXT,
  summary TEXT,
  output JSONB
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_agent_started ON agent_runs (agent_name, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_runs_status ON agent_runs (status) WHERE status = 'running';

CREATE TABLE IF NOT EXISTS insights (
  id BIGSERIAL PRIMARY KEY,
  agent_name TEXT NOT NULL,
  run_id BIGINT REFERENCES agent_runs (id) ON DELETE CASCADE,
  kind TEXT NOT NULL, -- 'competitor_signal', 'user_segment', 'opportunity', 'risk', ...
  subject TEXT,       -- e.g. competitor name, segment label
  headline TEXT NOT NULL,
  body TEXT,
  evidence JSONB,
  severity SMALLINT DEFAULT 2 CHECK (severity BETWEEN 1 AND 5),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_insights_recent ON insights (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_insights_kind ON insights (kind, created_at DESC);

CREATE TABLE IF NOT EXISTS campaigns (
  id BIGSERIAL PRIMARY KEY,
  proposed_by TEXT NOT NULL,                  -- which agent proposed it (usually 'cmo')
  proposed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  title TEXT NOT NULL,
  rationale TEXT NOT NULL,
  target_segment TEXT,
  channel TEXT,                               -- email, instagram, whatsapp, etc.
  content JSONB,                              -- the actual messages / copy
  status TEXT NOT NULL DEFAULT 'proposed'
    CHECK (status IN ('proposed','approved','rejected','executed','cancelled')),
  decided_by TEXT,
  decided_at TIMESTAMPTZ,
  executed_at TIMESTAMPTZ,
  execution_result JSONB
);
CREATE INDEX IF NOT EXISTS idx_campaigns_status ON campaigns (status, proposed_at DESC);

CREATE TABLE IF NOT EXISTS agent_memory (
  agent_name TEXT NOT NULL,
  key TEXT NOT NULL,
  value JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (agent_name, key)
);

CREATE TABLE IF NOT EXISTS competitors (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  homepage TEXT NOT NULL,
  pricing_page TEXT,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  notes TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed the initial competitor set for CHAQT.
INSERT INTO competitors (name, homepage, pricing_page) VALUES
  ('Topmate',      'https://topmate.io',    'https://topmate.io/pricing'),
  ('Superpeer',    'https://superpeer.com', 'https://superpeer.com/pricing'),
  ('Cal.com',      'https://cal.com',       'https://cal.com/pricing'),
  ('Stripe Link',  'https://stripe.com/payments/link', NULL),
  ('Cameo',        'https://www.cameo.com', NULL),
  ('Intro.co',     'https://intro.co',      NULL)
ON CONFLICT (name) DO NOTHING;
