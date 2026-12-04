-- 006: free-scout pipeline.
--
-- Stores URLs we discover from free sources (DuckDuckGo/Google HTML),
-- the crawl status, and the fields we extract from each page so the
-- pipeline is resumable and the dashboard can show WHY we reached
-- someone.
CREATE TABLE IF NOT EXISTS discovered_urls (
  id              SERIAL        PRIMARY KEY,
  url             TEXT          UNIQUE NOT NULL,
  source          TEXT          NOT NULL,
  query           TEXT,
  snippet         TEXT,
  discovered_at   TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
  crawled_at      TIMESTAMPTZ,
  crawl_status    TEXT,
  primary_email   TEXT,
  all_emails      JSONB,
  page_title      TEXT,
  bio             TEXT,
  headline        TEXT,
  target_id       INTEGER       REFERENCES targets(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS discovered_urls_pending_idx
  ON discovered_urls (discovered_at)
  WHERE crawled_at IS NULL;

CREATE INDEX IF NOT EXISTS discovered_urls_source_idx
  ON discovered_urls (source);

-- Soft-add optional columns on targets so the website crawler can file
-- website + source without blowing up if they are already there.
ALTER TABLE targets ADD COLUMN IF NOT EXISTS website TEXT;
ALTER TABLE targets ADD COLUMN IF NOT EXISTS source  TEXT;
