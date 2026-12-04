"""CHAQT Agents dashboard.

Focused on the acquisition pipeline:
  - Pending drafts (with one-click Approve / Reject)
  - Recent sends
  - Recent agent runs + insights
"""
from __future__ import annotations

import secrets
from typing import Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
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


# ---------- queries ----------

def _pipeline_counts() -> dict[str, int]:
    row = db.fetch_one(
        """
        SELECT
          (SELECT COUNT(*) FROM targets WHERE status='new')      AS new_targets,
          (SELECT COUNT(*) FROM outreach_drafts WHERE status='pending')  AS pending_drafts,
          (SELECT COUNT(*) FROM outreach_drafts WHERE status='approved') AS approved_drafts,
          (SELECT COUNT(*) FROM outreach_sent WHERE sent_at > NOW() - INTERVAL '7 days') AS sent_7d,
          (SELECT COUNT(*) FROM outreach_sent WHERE opened_at IS NOT NULL
                                                 AND sent_at > NOW() - INTERVAL '7 days') AS opened_7d,
          (SELECT COUNT(*) FROM outreach_sent WHERE signup_user_id IS NOT NULL) AS signups
        """
    )
    return row or {}


def _pending_drafts(limit: int = 40) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT d.id, d.subject, d.body, d.rationale, d.created_at, d.cost_usd,
               t.full_name, t.title, t.company, t.email, t.country,
               t.fit_score, t.fit_reason, t.linkedin_url, t.tags
          FROM outreach_drafts d
          JOIN targets t ON t.id = d.target_id
         WHERE d.status = 'pending'
         ORDER BY t.fit_score DESC NULLS LAST, d.created_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _recent_sent(limit: int = 25) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT s.sent_at, s.opened_at, s.clicked_at, s.replied_at, s.bounced,
               d.subject, t.full_name, t.email, t.title, t.company
          FROM outreach_sent s
          JOIN outreach_drafts d ON d.id = s.draft_id
          JOIN targets t ON t.id = s.target_id
         ORDER BY s.sent_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _recent_runs(limit: int = 15) -> list[dict[str, Any]]:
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


def _recent_scouted(limit: int = 50) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT id, full_name, title, company, email, country, city,
               fit_score, fit_reason, tags, linkedin_url, status, created_at
          FROM targets
         ORDER BY created_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _recent_insights(limit: int = 20) -> list[dict[str, Any]]:
    return db.fetch_all(
        """
        SELECT agent_name, kind, subject, headline, body, severity, created_at
          FROM insights
         ORDER BY severity DESC, created_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _scheduler_health() -> dict[str, Any]:
    """Diagnostic: last scheduler heartbeat + applied migrations.

    Lets remote callers tell whether the scheduler container is actually
    running (heartbeat recent) or silently hung / in a restart loop
    (heartbeat stale or missing).
    """
    out: dict[str, Any] = {}
    # last heartbeat
    try:
        row = db.fetch_one(
            "SELECT last_beat, EXTRACT(EPOCH FROM (NOW() - last_beat))::int AS age_seconds "
            "FROM scheduler_heartbeat WHERE id = 1"
        )
        if row:
            out["last_beat"] = row["last_beat"].isoformat() if row["last_beat"] else None
            out["age_seconds"] = row["age_seconds"]
            out["healthy"] = (row["age_seconds"] or 999999) < 600
        else:
            out["last_beat"] = None
            out["age_seconds"] = None
            out["healthy"] = False
            out["note"] = "no row (singleton missing)"
    except Exception as e:
        out["last_beat"] = None
        out["healthy"] = False
        out["error"] = f"{type(e).__name__}: {e}"
    # applied migrations
    try:
        rows = db.fetch_all("SELECT name, applied_at FROM _migrations ORDER BY name")
        out["migrations_applied"] = [
            {"name": r["name"], "applied_at": r["applied_at"].isoformat() if r["applied_at"] else None}
            for r in rows
        ]
    except Exception as e:
        out["migrations_applied"] = []
        out["migrations_error"] = f"{type(e).__name__}: {e}"
    return out


# ---------- routes ----------

@app.get("/healthz", response_class=HTMLResponse)
def healthz():
    return "ok"


@app.post("/drafts/{draft_id}/approve")
def approve_draft(draft_id: int, user: str = Depends(_check_auth)):
    db.execute(
        """
        UPDATE outreach_drafts
           SET status='approved', approved_by=%s, approved_at=NOW()
         WHERE id=%s AND status='pending'
        """,
        (user, draft_id),
    )
    return RedirectResponse(url="/", status_code=303)


@app.post("/drafts/{draft_id}/reject")
def reject_draft(
    draft_id: int,
    reason: str = Form(default=""),
    user: str = Depends(_check_auth),
):
    db.execute(
        """
        UPDATE outreach_drafts
           SET status='rejected', rejected_reason=%s, approved_by=%s, approved_at=NOW()
         WHERE id=%s AND status='pending'
        """,
        (reason[:500], user, draft_id),
    )
    return RedirectResponse(url="/", status_code=303)



from fastapi.responses import JSONResponse


def _funnel_notifications_sent(limit: int = 30) -> list[dict[str, Any]]:
    """Recent funnel-recovery notifications sent (for Claude's remote visibility)."""
    try:
        return db.fetch_all(
            """
            SELECT id, scenario, chaqt_user_id, title, sent_at
              FROM funnel_notifications_sent
             ORDER BY id DESC
             LIMIT %s
            """,
            (limit,),
        )
    except Exception:
        # Table may not exist yet before migration 003 runs
        return []


def _funnel_counts_by_scenario() -> list[dict[str, Any]]:
    try:
        return db.fetch_all(
            """
            SELECT scenario, COUNT(*) AS total,
                   MAX(sent_at) AS last_sent_at,
                   COUNT(*) FILTER (WHERE sent_at > NOW() - INTERVAL '24 hours') AS last_24h
              FROM funnel_notifications_sent
             GROUP BY scenario
             ORDER BY last_sent_at DESC NULLS LAST
            """
        )
    except Exception:
        return []


@app.get("/api/state", response_class=JSONResponse)
def api_state(_user: str = Depends(_check_auth)):
    """Compact JSON of the whole pipeline state. For programmatic/remote inspection.

    All timestamps are ISO-8601 UTC. Lists are bounded for speed.
    """
    def iso(v):
        if v is None:
            return None
        try:
            return v.isoformat()
        except Exception:
            return str(v)

    def clean(row: dict) -> dict:
        return {k: iso(v) if hasattr(v, "isoformat") else v for k, v in row.items()}

    counts = _pipeline_counts()
    runs = [clean(r) for r in _recent_runs(20)]
    scouted = [clean(t) for t in _recent_scouted(20)]
    insights = [clean(i) for i in _recent_insights(20)]
    pending = [clean(d) for d in _pending_drafts(20)]
    sent = [clean(s) for s in _recent_sent(20)]
    funnel_sent = [clean(n) for n in _funnel_notifications_sent(30)]
    funnel_by_scenario = [clean(r) for r in _funnel_counts_by_scenario()]
    sched_health = _scheduler_health()

    return {
        "now_utc": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "scheduler_health": sched_health,
        "pipeline_counts": counts,
        "recent_agent_runs": runs,
        "recent_scouted_targets": scouted,
        "recent_insights": insights,
        "pending_drafts": pending,
        "recent_sent": sent,
        "funnel_notifications": {
            "by_scenario": funnel_by_scenario,
            "recent_30": funnel_sent,
        },
    }


@app.get("/", response_class=HTMLResponse)
def index(_user: str = Depends(_check_auth)):
    counts = _pipeline_counts()
    pending = _pending_drafts()
    sent = _recent_sent()
    runs = _recent_runs()
    insights = _recent_insights()
    scouted = _recent_scouted()

    def kpi(label: str, value: Any) -> str:
        return f"<div class='kpi'><div class='kpi-val'>{value}</div><div class='kpi-lbl'>{label}</div></div>"

    def esc(s: Any) -> str:
        if s is None:
            return ""
        return (str(s)
                .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    def nl2br(s: str) -> str:
        return esc(s).replace("\n", "<br/>")

    def render_draft(d):
        tags = (d.get("tags") or [])
        tag_html = " ".join(f"<span class='tag'>{esc(t)}</span>" for t in tags)
        linkedin = (
            f"<a href='{esc(d['linkedin_url'])}' target='_blank'>LinkedIn Ã¢ÂÂ</a>"
            if d.get("linkedin_url") else ""
        )
        return f"""
<article class='draft'>
  <div class='draft-head'>
    <div>
      <strong>{esc(d['full_name'] or 'Ã¢ÂÂ')}</strong>
      <span class='muted'> ÃÂ· {esc(d.get('title') or '')} @ {esc(d.get('company') or '')}</span>
      <div class='muted small'>{esc(d.get('email'))} ÃÂ· {esc(d.get('country') or '')} {linkedin}</div>
      <div class='tags'>{tag_html}</div>
    </div>
    <div class='fit'>Fit: <strong>{d.get('fit_score') or 'Ã¢ÂÂ'}</strong>/10
      <div class='muted small'>{esc(d.get('fit_reason') or '')}</div>
    </div>
  </div>
  <div class='draft-meta muted small'>Why this message: {esc(d.get('rationale') or '')}</div>
  <div class='subject'><strong>Subject:</strong> {esc(d['subject'] or '')}</div>
  <div class='body'>{nl2br(d['body'] or '')}</div>
  <div class='actions'>
    <form method='post' action='/drafts/{d['id']}/approve' style='display:inline'>
      <button class='btn btn-approve' type='submit'>Ã¢ÂÂ Approve &amp; queue to send</button>
    </form>
    <form method='post' action='/drafts/{d['id']}/reject' style='display:inline'>
      <input type='text' name='reason' placeholder='reason (optional)' />
      <button class='btn btn-reject' type='submit'>Ã¢ÂÂ Reject</button>
    </form>
  </div>
</article>"""

    def render_sent(s):
        signals = []
        if s.get("opened_at"):  signals.append("<span class='sig ok'>opened</span>")
        if s.get("clicked_at"): signals.append("<span class='sig ok'>clicked</span>")
        if s.get("replied_at"): signals.append("<span class='sig ok'>replied</span>")
        if s.get("bounced"):    signals.append("<span class='sig bad'>bounced</span>")
        return (
            f"<tr><td>{s['sent_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td>{esc(s['full_name'])}<br/><span class='muted small'>{esc(s['email'])}</span></td>"
            f"<td>{esc(s['subject'])}</td>"
            f"<td>{' '.join(signals) or 'Ã¢ÂÂ'}</td></tr>"
        )

    def render_run(r):
        cost = f"${(r['cost_usd'] or 0):.3f}"
        return (
            f"<tr><td>{r['started_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td>{esc(r['agent_name'])}</td>"
            f"<td class='status status-{esc(r['status'])}'>{esc(r['status'])}</td>"
            f"<td>{cost}</td>"
            f"<td>{esc((r['summary'] or '')[:160])}</td></tr>"
        )

    def render_scouted(t):
        tags = (t.get("tags") or [])
        tag_html = " ".join(f"<span class='tag'>{esc(tt)}</span>" for tt in tags)
        linkedin = (
            f"<a href='{esc(t['linkedin_url'])}' target='_blank'>LinkedIn â</a>"
            if t.get("linkedin_url") else ""
        )
        status_cls = {"new":"status-running","drafted":"status-succeeded","sent":"status-succeeded","rejected":"status-failed"}.get(t.get("status") or "", "")
        return (
            f"<tr><td>{t['created_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td><strong>{esc(t.get('full_name') or 'â')}</strong><br/>"
            f"<span class='muted small'>{esc(t.get('title') or '')} @ {esc(t.get('company') or '')}</span></td>"
            f"<td>{esc(t.get('email') or '')}<br/><span class='muted small'>{esc(t.get('country') or '')}</span></td>"
            f"<td><strong>{t.get('fit_score') or 'â'}</strong>/10<br/><span class='muted small'>{esc((t.get('fit_reason') or '')[:120])}</span><div class='tags'>{tag_html}</div></td>"
            f"<td class='status {status_cls}'>{esc(t.get('status') or '')}</td>"
            f"<td>{linkedin}</td></tr>"
        )

    def render_insight(i):
        sev = int(i['severity'] or 2)
        return (
            f"<tr class='sev-{sev}'><td>{i['created_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td>{esc(i['agent_name'])}</td>"
            f"<td>{esc(i['kind'])}</td>"
            f"<td><strong>{esc(i['headline'])}</strong></td>"
            f"<td>{sev}</td></tr>"
        )

    html_doc = f"""<!doctype html>
<html lang='en'><head><meta charset='utf-8'/>
<title>CHAQT Agents</title>
<style>
  :root {{ --bg:#0e1116; --card:#161b22; --border:#2b313a; --text:#e5e9f0;
          --muted:#8a95a5; --accent:#88b1ff; --ok:#5fc07a; --bad:#ff6b6b; }}
  * {{ box-sizing: border-box; }}
  body {{ background:var(--bg); color:var(--text); font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif; margin:0; }}
  header {{ padding:20px 28px; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; }}
  header h1 {{ margin:0; font-size:18px; color:var(--accent); }}
  main {{ padding:20px 28px; max-width:1280px; margin:0 auto; }}
  section {{ background:var(--card); border:1px solid var(--border); border-radius:10px; margin-bottom:20px; padding:18px; }}
  section h2 {{ margin:0 0 12px 0; font-size:13px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; }}

  .kpis {{ display:grid; grid-template-columns:repeat(6,1fr); gap:12px; }}
  .kpi {{ background:var(--card); padding:14px; border:1px solid var(--border); border-radius:10px; }}
  .kpi-val {{ font-size:24px; font-weight:600; color:var(--accent); }}
  .kpi-lbl {{ font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; margin-top:4px; }}

  .draft {{ border:1px solid var(--border); border-radius:8px; padding:14px; margin-bottom:12px; background:#111621; }}
  .draft-head {{ display:flex; justify-content:space-between; gap:16px; margin-bottom:8px; }}
  .fit {{ text-align:right; min-width:120px; }}
  .draft-meta {{ margin-bottom:8px; padding:8px; background:#0e1116; border-radius:4px; }}
  .subject {{ margin-bottom:8px; }}
  .body {{ padding:12px; background:#0e1116; border-radius:6px; margin-bottom:12px; white-space:pre-wrap; font:13px/1.5 ui-monospace, SFMono-Regular,Menlo,monospace; }}
  .actions {{ display:flex; gap:8px; align-items:center; }}
  .btn {{ padding:8px 14px; border-radius:6px; border:0; cursor:pointer; font-weight:500; font-size:13px; }}
  .btn-approve {{ background:var(--ok); color:#0e1116; }}
  .btn-reject {{ background:var(--bad); color:#0e1116; }}
  .actions input {{ padding:7px 10px; border:1px solid var(--border); background:var(--bg); color:var(--text); border-radius:6px; margin-right:4px; font-size:13px; }}
  .tags {{ margin-top:6px; }}
  .tag {{ display:inline-block; background:rgba(136,177,255,.10); color:var(--accent); padding:1px 8px; border-radius:10px; font-size:11px; margin-right:4px; }}
  a {{ color:var(--accent); }}
  .muted {{ color:var(--muted); }} .small {{ font-size:12px; }}

  table {{ width:100%; border-collapse:collapse; }}
  th,td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ font-weight:500; color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }}
  .status {{ display:inline-block; padding:2px 8px; border-radius:4px; font-size:12px; }}
  .status-succeeded {{ background:rgba(95,192,122,.15); color:var(--ok); }}
  .status-failed {{ background:rgba(255,107,107,.15); color:var(--bad); }}
  .status-running {{ background:rgba(136,177,255,.15); color:var(--accent); }}
  .sig {{ display:inline-block; padding:1px 6px; border-radius:4px; font-size:11px; margin-right:2px; }}
  .sig.ok {{ background:rgba(95,192,122,.15); color:var(--ok); }}
  .sig.bad {{ background:rgba(255,107,107,.15); color:var(--bad); }}
  .sev-5 td, .sev-4 td {{ background:rgba(255,107,107,.05); }}
</style></head>
<body>
<header><h1>CHAQT Agents</h1></header>
<main>

  <section>
    <h2>Acquisition pipeline Ã¢ÂÂ last 7 days</h2>
    <div class='kpis'>
      {kpi("New targets", counts.get("new_targets",0))}
      {kpi("Pending review", counts.get("pending_drafts",0))}
      {kpi("Approved queue", counts.get("approved_drafts",0))}
      {kpi("Sent 7d", counts.get("sent_7d",0))}
      {kpi("Opened 7d", counts.get("opened_7d",0))}
      {kpi("Sign-ups", counts.get("signups",0))}
    </div>
  </section>

  <section>
    <h2>Pending drafts Ã¢ÂÂ approve one by one</h2>
    {''.join(render_draft(d) for d in pending) or "<div class='muted'>No pending drafts. Give the Scout + Writer a few minutes to run.</div>"}
  </section>

  <section>
    <h2>Recent sends</h2>
    <table><thead><tr><th>Sent</th><th>Recipient</th><th>Subject</th><th>Signals</th></tr></thead>
    <tbody>{''.join(render_sent(s) for s in sent) or "<tr><td colspan=4 class='muted'>no sends yet</td></tr>"}</tbody></table>
  </section>

  <section>
    <h2>Last 15 agent runs</h2>
    <table><thead><tr><th>Started</th><th>Agent</th><th>Status</th><th>Cost</th><th>Summary</th></tr></thead>
    <tbody>{''.join(render_run(r) for r in runs) or "<tr><td colspan=5 class='muted'>no runs yet</td></tr>"}</tbody></table>
  </section>

  <section>
    <h2>Recent insights</h2>
    <table><thead><tr><th>At</th><th>Agent</th><th>Kind</th><th>Headline</th><th>Sev</th></tr></thead>
    <tbody>{''.join(render_insight(i) for i in insights) or "<tr><td colspan=5 class='muted'>no insights yet</td></tr>"}</tbody></table>
  </section>

</main></body></html>"""
    return html_doc
