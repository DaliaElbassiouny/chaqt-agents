-- Funnel-recovery in-app notifications sent to CHAQT users.
-- One row per (user, scenario, send) so we can enforce cooldowns.

CREATE TABLE IF NOT EXISTS funnel_notifications_sent (
  id BIGSERIAL PRIMARY KEY,
  scenario TEXT NOT NULL,
  chaqt_user_id TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  provider_response JSONB,
  sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  opened_at TIMESTAMPTZ,
  tapped_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_fn_scenario_user ON funnel_notifications_sent (scenario, chaqt_user_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_fn_sent_at ON funnel_notifications_sent (sent_at DESC);
