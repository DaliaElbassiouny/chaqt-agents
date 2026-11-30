# CHAQT Agents

Production marketing-team-as-code for [chaqt.com](https://chaqt.com).

A small system of Claude-powered agents that study the market, analyze CHAQT's users, propose campaigns, and (with approval) execute them — running 24/7 on a self-hosted VPS, completely isolated from any other workload on the box.

## Agents

| Agent | Model | Schedule | Purpose |
|---|---|---|---|
| **CMO** | Claude Opus 4 | Weekly (Sunday 09:00 UTC) | Reads outputs from all other agents, sets priorities, drafts campaigns for human approval |
| **Market Intelligence** | Claude Sonnet 4.5 | Daily (06:00 UTC) | Monitors competitors (Cal.com, Topmate, Superpeer, Stripe Link, Cameo) + market trends |
| **Customer Intelligence** | Claude Sonnet 4.5 | Daily (07:00 UTC) | Pulls CHAQT + PostHog data, identifies segments and behavior shifts |

Future agents (not yet deployed): Campaign Executor, Content Factory, Performance Analyst, Growth Hacker.

## Architecture

```
┌─────────────────────────────────────────────────────┐
│ Hetzner VPS (chaqt.daliaqa.com)                     │
│                                                      │
│  /opt/n8n/          ← existing, untouched            │
│                                                      │
│  /opt/chaqt-agents/                                  │
│    ├── Postgres (shared state, agent memory)         │
│    ├── Scheduler (APScheduler, runs agent crons)     │
│    ├── Dashboard (FastAPI, read-only UI for Dalia)   │
│    └── Agent runs (ephemeral containers, on-schedule)│
└─────────────────────────────────────────────────────┘
          ▲
          │ SSH deploy on git push
          │
┌─────────────────────────────────────────────────────┐
│ GitHub (DaliaElbassiouny/chaqt-agents)              │
│   main branch → GitHub Actions → ssh deploy@...     │
└─────────────────────────────────────────────────────┘
```

## Deployment

Every push to `main` triggers `.github/workflows/deploy.yml` which:

1. SSHes to the server as the `deploy` user (whose only access is `/opt/chaqt-agents/`)
2. Pulls the latest code into `/opt/chaqt-agents/`
3. Runs `docker compose up -d --build`

The n8n stack (production notifications pipeline) is on a different Docker Compose project, different bridge network, different directory — the deploy user cannot touch it.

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
├── .github/workflows/deploy.yml   # CI/CD
├── docker-compose.yml             # Full stack (postgres, scheduler, dashboard)
├── Dockerfile                     # Shared Python image for all agents
├── requirements.txt               # Python deps
├── shared/                        # Common infrastructure
│   ├── config.py                  # env loading
│   ├── logger.py                  # structured logging
│   ├── db.py                      # Postgres pool
│   ├── claude.py                  # Claude API client with prompt caching
│   ├── chaqt_client.py            # CHAQT admin API
│   ├── posthog_client.py          # PostHog HogQL client
│   └── notifier.py                # Human-in-loop notifications
├── agents/
│   ├── market_intel/
│   ├── customer_intel/
│   └── cmo/
├── scheduler/main.py              # APScheduler entry point
├── dashboard/app.py               # FastAPI dashboard
└── migrations/                    # SQL schema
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
