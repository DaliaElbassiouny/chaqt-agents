-- Singleton heartbeat row that the scheduler updates every minute.
-- The Docker healthcheck (scheduler/healthcheck.py) reads last_beat;
-- if it's older than 10 minutes, the healthcheck exits 1 and the
-- autoheal container in docker-compose.yml restarts the scheduler.
--
-- Why: APScheduler can silently hang (deadlock, or a request with no
-- timeout blocks a worker forever). A hung Python process keeps the
-- container alive from Docker's perspective, so `restart: unless-stopped`
-- alone never kicks in. A heartbeat + healthcheck + autoheal closes
-- that gap.

CREATE TABLE IF NOT EXISTS scheduler_heartbeat (
  id        SMALLINT     PRIMARY KEY,
  last_beat TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  CONSTRAINT scheduler_heartbeat_singleton CHECK (id = 1)
);

INSERT INTO scheduler_heartbeat (id, last_beat)
VALUES (1, NOW())
ON CONFLICT (id) DO NOTHING;
