# CHAQT Agents

Production marketing-team-as-code for [chaqt.com](https://chaqt.com).

A small system of Claude-powered agents that study the market, analyze CHAQT's users, propose campaigns, and (with approval) execute them â running 24/7 on a self-hosted VPS, completely isolated from any other workload on the box.

## Agents

| Agent | Model | Schedule | Purpose |
|---|---|---|---|
| **CMO** | Claude Opus 4 | Weekly (Sunday 09:00 UTC) | Reads outputs from all other agents, sets priorities, drafts campaigns for human approval |
| **Market Intelligence** | Claude Sonnet 4.5 | Daily (06:00 UTC) | Monitors competitors (Cal.com, Topmate, Superpeer, Stripe Link, Cameo) + market trends |
| **Customer Intelligence** | Claude Sonnet 4.5 | Daily (07:00 UTC) | Pulls CHAQT + PostHog data, identifies segments and behavior shifts |

Future agents (not yet deployed): Campaign Executor, Content Factory, Performance Analyst, Growth Hacker.

## Architecture

```
âââââââââââââââââââââââââââââââââââââââââââââââââââââââ
â Hetzner VPS (chaqt.daliaqa.com)                     â
â                                                      â
â  /opt/n8n/          â existing, untouched            â
â                                                      â
â  /opt/chaqt-agents/                                  â
â    âââ Postgres (shared state, agent memory)         â
â    âââ Scheduler (APScheduler, runs agent crons)     â
â    âââ Dashboard (FastAPI, read-only UI for Dalia)   â
â    âââ Agent runs (ephemeral containers, on-schedule)â
âââââââââââââââââââââââââââââââââââââââââââââââââââââââ
          â²
          â SSH deploy on git push
          â
âââââââââââââââââââââââââââââââââââââââââââââââââââââââ
â GitHub (DaliaElbassiouny/chaqt-agents)              â
â   main branch â GitHub Actions â ssh deploy@...     â
âââââââââââââââââââââââââââââââââââââââââââââââââââââââ
```

## Deployment

Every push to `main` triggers `.github/workflows/deploy.yml` which:

1. SSHes to the server as the `deploy` user (whose only access is `/opt/chaqt-agents/`)
2. Pulls the latest code into `/opt/chaqt-agents/`
3. Runs `docker compose up -d --build`

The n8n stack (production notifications pipeline) is on a different Docker Compose project, different bridge network, different directory â the deploy user cannot touch it.

## Required secrets (GitHub repo settings)

| Secret | What it is |
|---|---|
| `SSH_PRIVATE_KEY` | Deploy private key (matches public key in `/home/deploy/.ssh/authorized_keys`) |
| `SSH_HOST` | `chaqt.daliaqa.com` |
| `SSH_USER` | `deploy` |
| `CLAUDE_API_KEY` | Anthropic API key |
| `CHAQT_ADMIN_EMAIL` | Admin email for CHAQT API |
| `CHAQT_ADMIN_PASSWORD` | Admin password |
| `POSTHOG_API_KEY` | PostHog personal API key (read-only) |
| `POSTHOG_PROJECT_ID` | PostHog project ID |
| `RESEND_API_KEY` | Resend API key for notifications |
| `WHATSAPP_DALIA_NUMBER` | Where to send approval requests |
| `POSTGRES_PASSWORD` | Random strong password for internal Postgres |

## Repo layout

```
chaqt-agents/
âââ .github/workflows/deploy.yml   # CI/CD
âââ docker-compose.yml             # Full stack (postgres, scheduler, dashboard)
âââ Dockerfile                     # Shared Python image for all agents
âââ requirements.txt               # Python deps
âââ shared/                        # Common infrastructure
â   âââ config.py                  # env loading
â   âââ logger.py                  # structured logging
â   âââ db.py                      # Postgres pool
â   âââ claude.py                  # Claude API client with prompt caching
â   âââ chaqt_client.py            # CHAQT admin API
â   âââ posthog_client.py          # PostHog HogQL client
â   âââ notifier.py                # Human-in-loop notifications
âââ agents/
â   âââ market_intel/
â   âââ customer_intel/
â   âââ cmo/
âââ scheduler/main.py              # APScheduler entry point
âââ dashboard/app.py               # FastAPI dashboard
âââ migrations/                    # SQL schema
```

## Running locally (not required for production)

```bash
cp .env.example .env
# fill in the secrets
docker compose up --build
```

Dashboard will be at `http://localhost:8080`.

## Operating notes

- Agents write their findings to the `agent_runs` and `insights` tables
- The CMO agent reads those tables each week before planning
- Any campaign requiring approval sends a WhatsApp message to Dalia with a one-click approve/reject link
- Nothing publishes or sends real emails without explicit human approval in Phase 1


## Dashboard URL

Live dashboard: https://agents.daliaqa.com (behind HTTP Basic Auth)
