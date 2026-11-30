"""Top-level scheduler.

By default this container does NOT fire any agent automatically.
Set SCHEDULER_CRON_ENABLED=true in .env only after you've manually verified
that each agent produces sensible output.

To run an agent on demand (no cron needed):

    docker compose exec scheduler python -m scheduler.run_once market_intel
    docker compose exec scheduler python -m scheduler.run_once customer_intel
    docker compose exec scheduler python -m scheduler.run_once cmo
"""
from __future__ import annotations

import signal
import sys
import time

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from agents.cmo.agent import CMOAgent
from agents.customer_intel.agent import CustomerIntelAgent
from agents.market_intel.agent import MarketIntelAgent
from shared.config import get_config
from shared.logger import get_logger


log = get_logger("scheduler")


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
        time.sleep(60)


def main():
    cfg = get_config()
    if not cfg.scheduler_cron_enabled:
        _idle_forever()
        return

    scheduler = BlockingScheduler(timezone="UTC")

    # Weekly competitor monitoring: Monday 06:00 UTC.
    scheduler.add_job(
        run_market_intel,
        CronTrigger(day_of_week="mon", hour=6, minute=0),
        id="market_intel_weekly",
        name="Market Intelligence (weekly)",
        max_instances=1,
        misfire_grace_time=3600,
    )

    # Weekly customer analysis: Monday 07:00 UTC.
    scheduler.add_job(
        run_customer_intel,
        CronTrigger(day_of_week="mon", hour=7, minute=0),
        id="customer_intel_weekly",
        name="Customer Intelligence (weekly)",
        max_instances=1,
        misfire_grace_time=3600,
    )

    # Weekly strategic plan: Sunday 09:00 UTC.
    scheduler.add_job(
        run_cmo,
        CronTrigger(day_of_week="sun", hour=9, minute=0),
        id="cmo_weekly",
        name="CMO weekly plan",
        max_instances=1,
        misfire_grace_time=6 * 3600,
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
