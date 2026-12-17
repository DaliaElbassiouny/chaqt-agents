"""Top-level scheduler.

By default this container does NOT fire any agent automatically.
Set SCHEDULER_CRON_ENABLED=true in .env only after you've manually verified
that each agent produces sensible output.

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
from agents.engagement_tracker.agent import EngagementTrackerAgent
from agents.expert_scout.agent import ExpertScoutAgent
from agents.funnel_recovery.agent import FunnelRecoveryAgent
from agents.google_search_scout.agent import GoogleSearchScoutAgent
from agents.market_intel.agent import MarketIntelAgent
from agents.outreach_writer.agent import OutreachWriterAgent
from agents.replies_watcher.agent import RepliesWatcherAgent
from agents.sender.agent import SenderAgent
from agents.signup_matcher.agent import SignupMatcherAgent
from agents.website_crawler.agent import WebsiteCrawlerAgent
from shared.config import get_config
from shared.db import execute as db_execute
from shared.logger import get_logger


log = get_logger("scheduler")


def _ensure_heartbeat_table():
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
    try:
        db_execute("UPDATE scheduler_heartbeat SET last_beat = NOW() WHERE id = 1")
    except Exception:
        log.exception("heartbeat.failed")


def run_market_intel():
    try: MarketIntelAgent().execute()
    except Exception: log.exception("market_intel.unhandled")


def run_customer_intel():
    try: CustomerIntelAgent().execute()
    except Exception: log.exception("customer_intel.unhandled")


def run_cmo():
    try: CMOAgent().execute()
    except Exception: log.exception("cmo.unhandled")


def run_expert_scout():
    try: ExpertScoutAgent().execute()
    except Exception: log.exception("expert_scout.unhandled")


def run_outreach_writer():
    try: OutreachWriterAgent().execute()
    except Exception: log.exception("outreach_writer.unhandled")


def run_funnel_recovery():
    try: FunnelRecoveryAgent().execute()
    except Exception: log.exception("funnel_recovery.unhandled")


def run_sender():
    try: SenderAgent().execute()
    except Exception: log.exception("sender.unhandled")


def run_replies_watcher():
    try: RepliesWatcherAgent().execute()
    except Exception: log.exception("replies_watcher.unhandled")


def run_engagement_tracker():
    try: EngagementTrackerAgent().execute()
    except Exception: log.exception("engagement_tracker.unhandled")


def run_signup_matcher():
    try: SignupMatcherAgent().execute()
    except Exception: log.exception("signup_matcher.unhandled")


def run_google_search_scout():
    try: GoogleSearchScoutAgent().execute()
    except Exception: log.exception("google_search_scout.unhandled")


def run_website_crawler():
    try: WebsiteCrawlerAgent().execute()
    except Exception: log.exception("website_crawler.unhandled")


def _idle_forever():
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
    try:
        from shared.migrations import run_pending
        n = run_pending()
        log.info("migrations.result", applied=n)
    except Exception:
        log.exception("migrations.startup_failed")

    _ensure_heartbeat_table()
    _write_heartbeat()

    cfg = get_config()
    log.info("scheduler.config", cron_enabled=cfg.scheduler_cron_enabled)
    if not cfg.scheduler_cron_enabled:
        _idle_forever()
        return

    scheduler = BlockingScheduler(timezone="UTC")

    # --- Heartbeat ---
    scheduler.add_job(
        _write_heartbeat,
        CronTrigger(minute="*"),
        id="scheduler_heartbeat_1min",
        name="Scheduler heartbeat (every minute)",
        max_instances=1, misfire_grace_time=30,
    )

    # --- Analytical layer (weekly) ---
    scheduler.add_job(run_market_intel,   CronTrigger(day_of_week="mon", hour=6, minute=0),
                      id="market_intel_weekly",   name="Market Intelligence (weekly)",
                      max_instances=1, misfire_grace_time=3600)
    scheduler.add_job(run_customer_intel, CronTrigger(day_of_week="mon", hour=7, minute=0),
                      id="customer_intel_weekly", name="Customer Intelligence (weekly)",
                      max_instances=1, misfire_grace_time=3600)
    scheduler.add_job(run_cmo,            CronTrigger(day_of_week="sun", hour=9, minute=0),
                      id="cmo_weekly",           name="CMO weekly plan",
                      max_instances=1, misfire_grace_time=6 * 3600)

    # --- Acquisition pipeline (24/7 continuous) ---
    scheduler.add_job(run_expert_scout,
                      CronTrigger(hour="*/4", minute=0),
                      id="expert_scout_4h", name="Expert Scout (every 4h, 24/7)",
                      max_instances=1, misfire_grace_time=3600)
    scheduler.add_job(run_outreach_writer,
                      CronTrigger(minute="15,45"),
                      id="outreach_writer_30min", name="Outreach Writer (every 30 min, 24/7)",
                      max_instances=1, misfire_grace_time=1800)
    scheduler.add_job(run_funnel_recovery,
                      CronTrigger(hour="8-22/2", minute=25),
                      id="funnel_recovery_2h", name="Funnel Recovery (every 2h, polite)",
                      max_instances=1, misfire_grace_time=1800)
    scheduler.add_job(run_sender,
                      CronTrigger(hour="6-22", minute="*/30"),
                      id="sender_30min_daytime", name="Sender (every 30 min, 6-22 UTC)",
                      max_instances=1, misfire_grace_time=1800)

    # --- Feedback loop ---
    # Reply watcher: check Reamaze every 10 minutes for new replies.
    scheduler.add_job(run_replies_watcher,
                      CronTrigger(minute="*/10"),
                      id="replies_watcher_10min",
                      name="Replies Watcher (Reamaze, every 10 min)",
                      max_instances=1, misfire_grace_time=600)
    # Signup matcher: PostHog query every 30 minutes to attribute signups.
    scheduler.add_job(run_signup_matcher,
                      CronTrigger(minute="5,35"),
                      id="signup_matcher_30min",
                      name="Signup Matcher (PostHog, every 30 min)",
                      max_instances=1, misfire_grace_time=600)
    scheduler.add_job(run_engagement_tracker,
                      CronTrigger(minute="20,50"),
                      id="engagement_tracker_30min",
                      name="Engagement Tracker (Resend opens/clicks, every 30 min)",
                      max_instances=1, misfire_grace_time=600)

    # --- Free-scout pipeline (parallel to Apollo) ---
    # Google Search Scout: every 6 hours, ~50 s per run — polite.
    scheduler.add_job(run_google_search_scout,
                      CronTrigger(hour="*/6", minute=45),
                      id="google_search_scout_6h",
                      name="Google Search Scout (DuckDuckGo, every 6h)",
                      max_instances=1, misfire_grace_time=1800)
    # Website Crawler: every 2 hours, pulls pending URLs and extracts.
    scheduler.add_job(run_website_crawler,
                      CronTrigger(hour="*/2", minute=50),
                      id="website_crawler_2h",
                      name="Website Crawler (pending URLs, every 2h)",
                      max_instances=1, misfire_grace_time=1800)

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
