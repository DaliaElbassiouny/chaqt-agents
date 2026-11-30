"""Read-only dashboard — a single page Dalia opens to see what the agents did."""
from __future__ import annotations

import secrets
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from shared import db
from shared.config import get_config


app = FastAPI(title="CHAQT Agents Dashboard", docs_url=None, redoc_url=None)
security = HTTPBasic()


def _check_auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    cfg = get_config()
    user_ok = secrets.compare_digest(credentials.username, cfg.dashboard_basic_auth_user)
    pass_ok = bool(cfg.dashboard_basic_auth_pass) and secrets.compare_digest(
        credentials.password, cfg.dashboard_basic_auth_pass
    )
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def _recent_runs(limit: int = 20) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT id, agent_name, status, started_at, finished_at,
               cost_usd, input_tokens, output_tokens, summary
          FROM agent_runs
         ORDER BY started_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _recent_insights(limit: int = 30) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT agent_name, kind, subject, headline, body, severity, created_at
          FROM insights
         ORDER BY created_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _proposed_campaigns(limit: int = 15) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT id, proposed_by, title, rationale, target_segment, channel,
               content, status, proposed_at
          FROM campaigns
         ORDER BY proposed_at DESC
         LIMIT %s
        """,
        (limit,),
    )


@app.get("/healthz", response_class=HTMLResponse)
def healthz():
    return "ok"


@app.get("/", response_class=HTMLResponse)
def index(_user: str = Depends(_check_auth)):
    runs = _recent_runs()
    insights = _recent_insights()
    campaigns = _proposed_campaigns()

    def render_run(r):
        cost = f"${(r['cost_usd'] or 0):.3f}"
        return (
            f"<tr><td>{r['started_at'].strftime('%Y-%m-%d %H:%M')}</td>"
            f"<td>{r['agent_name']}</td>"
            f"<td class='status status-{r['status']}'>{r['status']}</td>"
            f"<td>{cost}</td>"
            f"<td>{(r['summary'] or '')[:160]}</td></tr>"
        )

    def render_insight(i):
        sev = int(i['severity'] or 2)
        return (
            f"<tr class='sev-{sev}'>"
            f"<td>{i['created_at'].strftime('%Y-%m-%d %H:%M')}</td>"
            f"<td>{i['agent_name']}</td>"
            f"<td>{i['kind']}</td>"
            f"<td>{i['subject'] or ''}</td>"
            f"<td><strong>{i['headline']}</strong><br/>{(i['body'] or '')[:300]}</td>"
            f"<td>{sev}</td></tr>"
        )

    def render_campaign(c):
        return (
            f"<tr><td>{c['proposed_at'].strftime('%Y-%m-%d %H:%M')}</td>"
            f"<td>{c['proposed_by']}</td>"
            f"<td><strong>{c['title']}</strong><br/>"
            f"<small>Segment: {c['target_segment'] or '—'} · Channel: {c['channel'] or '—'}</small></td>"
            f"<td>{c['rationale'][:300]}</td>"
            f"<td class='status status-{c['status']}'>{c['status']}</td></tr>"
        )

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" />
<title>CHAQT Agents</title>
<style>
  :root {{
    --bg:#0e1116; --card:#161b22; --border:#2b313a; --text:#e5e9f0;
    --muted:#8a95a5; --accent:#88b1ff; --ok:#5fc07a; --bad:#ff6b6b;
  }}
  body {{ background:var(--bg); color:var(--text); font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif; margin:0; }}
  header {{ padding:20px 28px; border-bottom:1px solid var(--border); }}
  h1 {{ margin:0; font-size:18px; color:var(--accent); }}
  main {{ padding:20px 28px; max-width:1200px; margin:0 auto; }}
  section {{ background:var(--card); border:1px solid var(--border); border-radius:10px; margin-bottom:20px; padding:18px; }}
  section h2 {{ margin:0 0 12px 0; font-size:14px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ font-weight:500; color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }}
  .status {{ display:inline-block; padding:2px 8px; border-radius:4px; font-size:12px; }}
  .status-succeeded, .status-approved {{ background:rgba(95,192,122,.15); color:var(--ok); }}
  .status-failed, .status-rejected {{ background:rgba(255,107,107,.15); color:var(--bad); }}
  .status-running, .status-proposed {{ background:rgba(136,177,255,.15); color:var(--accent); }}
  .sev-5 td, .sev-4 td {{ background:rgba(255,107,107,.05); }}
  small {{ color:var(--muted); }}
</style></head>
<body>
<header><h1>CHAQT Agents</h1></header>
<main>
  <section>
    <h2>Last 20 agent runs</h2>
    <table><thead><tr><th>Started</th><th>Agent</th><th>Status</th><th>Cost</th><th>Summary</th></tr></thead>
    <tbody>{''.join(render_run(r) for r in runs) or '<tr><td colspan=5>no runs yet</td></tr>'}</tbody></table>
  </section>

  <section>
    <h2>Recent insights</h2>
    <table><thead><tr><th>At</th><th>Agent</th><th>Kind</th><th>Subject</th><th>Headline / body</th><th>Sev</th></tr></thead>
    <tbody>{''.join(render_insight(i) for i in insights) or '<tr><td colspan=6>no insights yet</td></tr>'}</tbody></table>
  </section>

  <section>
    <h2>Proposed campaigns (awaiting review)</h2>
    <table><thead><tr><th>Proposed</th><th>By</th><th>Campaign</th><th>Rationale</th><th>Status</th></tr></thead>
    <tbody>{''.join(render_campaign(c) for c in campaigns) or '<tr><td colspan=5>no campaigns yet</td></tr>'}</tbody></table>
  </section>
</main></body></html>"""
    return html
