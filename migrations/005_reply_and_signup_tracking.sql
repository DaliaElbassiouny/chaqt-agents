-- Enrich outreach_sent with the reply body + Reamaze conversation link
-- so the dashboard can show WHAT the person replied, not just that they did.
-- signup_matched_at tracks when the signup_matcher agent last checked this row
-- (lets it skip rows it already decided on).

ALTER TABLE outreach_sent
  ADD COLUMN IF NOT EXISTS reply_text              TEXT,
  ADD COLUMN IF NOT EXISTS reply_conversation_url  TEXT,
  ADD COLUMN IF NOT EXISTS reply_from_email        TEXT,
  ADD COLUMN IF NOT EXISTS signup_matched_at       TIMESTAMPTZ;

-- The replies_watcher + signup_matcher JOIN outreach_sent to targets on
-- lower(target.email); make that side fast.
CREATE INDEX IF NOT EXISTS targets_email_lower_idx
    ON targets (lower(email));
