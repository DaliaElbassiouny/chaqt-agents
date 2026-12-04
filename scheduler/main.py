"""Top-level scheduler.

By default this container does NOT fire any agent automatically.
Set SCHEDULER_CRON_ENABLED=true in .env only after you've manually verified
that each agent produces sensible output.

To run an agent on demand (no cron needed):

    docker compose exec scheduler python -m scheduler.run_once market_intel
    docker compose exec scheduler python -m scheduler.run_once customer_intel
    docker compose exec scheduler python -m scheduler.run_once cmo

Health / self-heal:
  The scheduler writes a row to `scheduler_heartbeat` every minute.
  Docker's HEALTHCHECK runs scheduler/healthcheck.py, which marks the
  container unhealthy if the heartbeat is older than 10 minutes. The
  `autoheal` container in docker-compose.yml then recreates it.
"""
from __future__ import annotations

import signal
import sys
import time

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from agents.cmo.agent import CMOAgent
from agents.customer_intel.agent import CustomerIntelAgent
from agents.expert_scout.agent import ExpertScoutAgent
from agents.funnel_recovery.agent import FunnelRecoveryAgent
from agents.market_intel.agent import MarketIntelAgent
from agents.outreach_writer.agent import OutreachWriterAgent
from agents.sender.agent import SenderAgent
from shared.config import get_config
from shared.db import execute as db_execute
from shared.logger import get_logger


log = get_logger("scheduler")


def _ensure_heartbeat_table():
    """Create the scheduler_heartbeat singleton table if the migration hasn't.

    Idempotent. Run at startup before anything else touches the heartbeat.
    Belt-and-suspenders in case migration 004 didn't apply for any reason
    (stale image, cache, etc).
    """
    try:
        db_execute(
            """
            CREATE TABLE IF NOT EXISTS scheduler_heartbeat (
              id        SMALLINT     PRIMARY KEY,
              last_beat TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
              CONSTRAINT scheduler_heartbeat_singleton CHECK (id = 1)
            )
            """
        )
        db_execute(
            "INSERT INTO scheduler_heartbeat (id, last_beat) VALUES (1, NOW()) "
            "ON CONFLICT (id) DO NOTHING"
        )
    except Exception:
        log.exception("heartbeat_table.ensure_failed")


def _write_heartbeat():
    """Update the singleton heartbeat row. Called every minute.

    Wrapped in try/except so a transient DB blip never kills the
    scheduler loop. The healthcheck has a 10-minute window, which
    easily absorbs a short Postgres restart.
    """
    try:
        db_execute("UPDATE scheduler_heartbeat SET last_beat = NOW() WHERE id = 1")
    except Exception:
        log.exception("heartbeat.failed")


def run_market_intel():
    try:
        MarketIntelAgent().execute()
    except Exception:
        log.exception("market_intel.unhandled")


def run_customer_intel():
    try:
        CustomerIntelAgent().execute()
    except Exception:
        log.exception("customer_intel.unhandled")


def run_cmo():
    try:
        CMOAgent().execute()
    except Exception:
        log.exception("cmo.unhandled")


def run_expert_scout():
    try:
        ExpertScoutAgent().execute()
    except Exception:
        log.exception("expert_scout.unhandled")


def run_outreach_writer():
    try:
        OutreachWriterAgent().execute()
    except Exception:
        log.exception("outreach_writer.unhandled")


def run_funnel_recovery():
    try:
        FunnelRecoveryAgent().execute()
    except Exception:
        log.exception("funnel_recovery.unhandled")


def run_sender():
    try:
        SenderAgent().execute()
    except Exception:
        log.exception("sender.unhandled")


def _idle_forever():
    """Keep the container alive so `docker exec` works, without firing anything."""
    log.info("scheduler.idle", reason="SCHEDULER_CRON_ENABLED=false")
    stop = False

    def _stop(signum, _frame):
        nonlocal stop
        log.info("scheduler.shutdown", signal=signum)
        stop = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    while not stop:
        _write_heartbeat()
        time.sleep(60)


def main():
    # Apply any pending SQL migrations before doing anything.
    try:
        from shared.migrations import run_pending
        n = run_pending()
        log.info("migrations.result", applied=n)
    except Exception:
        log.exception("migrations.startup_failed")

    # Belt-and-suspenders: ensure heartbeat table exists even if migration
    # runner skipped it for any reason.
    _ensure_heartbeat_table()

    # First heartbeat as soon as DB is reachable, so the healthcheck
    # passes well before the 10-minute window.
    _write_heartbeat()

    cfg = get_config()
    log.info("scheduler.config", cron_enabled=cfg.scheduler_cron_enabled)
    if not cfg.scheduler_cron_enabled:
        _idle_forever()
        return

    scheduler = BlockingScheduler(timezone="UTC")

    # --- Heartbeat (every minute) ---
    # Must stay first and never be removed: the container's healthcheck
    # depends on it.
    scheduler.add_job(
        _write_heartbeat,
        CronTrigger(minute="*"),
        id="scheduler_heartbeat_1min",
        name="Scheduler heartbeat (every minute)",
        max_instances=1, misfire_grace_time=30,
    )

    # --- Analytical layer (weekly) ---
    scheduler.add_job(
        run_market_intel,
        CronTrigger(day_of_week="mon", hour=6, minute=0),
        id="market_intel_weekly",
        name="Market Intelligence (weekly)",
        max_instances=1, misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_customer_intel,
        CronTrigger(day_of_week="mon", hour=7, minute=0),
        id="customer_intel_weekly",
        name="Customer Intelligence (weekly)",
        max_instances=1, misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_cmo,
        CronTrigger(day_of_week="sun", hour=9, minute=0),
        id="cmo_weekly",
        name="CMO weekly plan",
        max_instances=1, misfire_grace_time=6 * 3600,
    )

    # --- Acquisition pipeline (24/7 continuous) ---
    scheduler.add_job(
        run_expert_scout,
        CronTrigger(hour="*/4", minute=0),
        id="expert_scout_4h",
        name="Expert Scout (every 4h, 24/7)",
        max_instances=1, misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_outreach_writer,
        CronTrigger(minute=15),
        id="outreach_writer_hourly",
        name="Outreach Writer (every hour, 24/7)",
        max_instances=1, misfire_grace_time=3600,
    )
    scheduler.add_job(
        run_funnel_recovery,
        CronTrigger(hour="8-22/2", minute=25),
        id="funnel_recovery_2h",
        name="Funnel Recovery notifications (every 2h, polite hours)",
        max_instances=1, misfire_grace_time=1800,
    )
    scheduler.add_job(
        run_sender,
        CronTrigger(hour="8-20", minute="*/30"),
        id="sender_30min_daytime",
        name="Sender (every 30 min, polite hours)",
        max_instances=1, misfire_grace_time=1800,
    )

    def shutdown(signum, _frame):
        log.info("scheduler.shutdown", signal=signum)
        scheduler.shutdown(wait=False)
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    log.info("scheduler.starting", cron_enabled=True)
    scheduler.start()


if __name__ == "__main__":
    main()
