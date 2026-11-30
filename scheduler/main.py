"""Top-level scheduler. Runs forever, fires each agent on its cron."""
from __future__ import annotations

import signal
import sys
import time

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from agents.cmo.agent import CMOAgent
from agents.customer_intel.agent import CustomerIntelAgent
from agents.market_intel.agent import MarketIntelAgent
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


def main():
    scheduler = BlockingScheduler(timezone="UTC")

    # Daily competitor monitoring at 06:00 UTC
    scheduler.add_job(
        run_market_intel,
        CronTrigger(hour=6, minute=0),
        id="market_intel_daily",
        name="Market Intelligence (daily)",
        max_instances=1,
        misfire_grace_time=3600,
    )

    # Daily customer analysis at 07:00 UTC (after market intel)
    scheduler.add_job(
        run_customer_intel,
        CronTrigger(hour=7, minute=0),
        id="customer_intel_daily",
        name="Customer Intelligence (daily)",
        max_instances=1,
        misfire_grace_time=3600,
    )

    # Weekly strategic plan on Sunday 09:00 UTC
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

    log.info("scheduler.starting")
    scheduler.start()


if __name__ == "__main__":
    main()
