"""Run a single agent on demand, without the scheduler.

Usage (from inside the server, after the stack is deployed):

    docker compose exec scheduler python -m scheduler.run_once market_intel
    docker compose exec scheduler python -m scheduler.run_once customer_intel
    docker compose exec scheduler python -m scheduler.run_once cmo

This is the normal way to drive the agents while you're validating quality.
When you're happy with the output, set SCHEDULER_CRON_ENABLED=true in .env
and restart the scheduler container to let the cron take over.
"""
from __future__ import annotations

import sys

from agents.cmo.agent import CMOAgent
from agents.customer_intel.agent import CustomerIntelAgent
from agents.expert_scout.agent import ExpertScoutAgent
from agents.market_intel.agent import MarketIntelAgent
from agents.outreach_writer.agent import OutreachWriterAgent
from agents.sender.agent import SenderAgent
from agents.funnel_recovery.agent import FunnelRecoveryAgent
from shared.logger import get_logger


AGENTS = {
    "market_intel":    MarketIntelAgent,
    "customer_intel":  CustomerIntelAgent,
    "cmo":             CMOAgent,
    "expert_scout":    ExpertScoutAgent,
    "outreach_writer": OutreachWriterAgent,
    "sender":          SenderAgent,
    "funnel_recovery": FunnelRecoveryAgent,
}


def main() -> int:
    log = get_logger("run_once")

    if len(sys.argv) != 2 or sys.argv[1] not in AGENTS:
        print(f"usage: python -m scheduler.run_once <{'|'.join(AGENTS)}>", file=sys.stderr)
        return 2

    name = sys.argv[1]
    cls = AGENTS[name]
    log.info("run_once.start", agent=name)
    try:
        run_id = cls().execute()
    except Exception:
        log.exception("run_once.failed", agent=name)
        return 1
    log.info("run_once.ok", agent=name, run_id=run_id)
    print(f"â {name} run #{run_id} succeeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
