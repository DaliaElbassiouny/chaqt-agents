"""CHAQT Agents dashboard.

Focused on the acquisition pipeline:
  - Pending drafts (with one-click Approve / Reject)
  - Recent sends (with cost, fit reason, signals)
  - Recent agent runs + insights
  - Cost / value KPIs for stakeholders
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
          (SELECT COUNT(*) FROM outreach_sent WHERE replied_at IS NOT NULL
                                                 AND sent_at > NOW() - INTERVAL '7 days') AS replied_7d,
          (SELECT COUNT(*) FROM outreach_sent WHERE signup_user_id IS NOT NULL) AS signups
        """
    )
    return row or {}


def _cost_kpis_7d() -> dict[str, Any]:
    """Cost breakdown so stakeholders can judge CAC.

    - total_cost_7d: sum of every agent_runs.cost_usd in the last 7d
    - sent_7d: emails actually sent in last 7d
    - avg_cost_per_email: total_cost_7d / sent_7d (NULL if no sends)
    - per_agent_7d: list of {agent, total_cost, runs} ordered by cost desc
    """
    totals = db.fetch_one(
        """
        SELECT
          COALESCE(SUM(cost_usd), 0)::numeric(12,4) AS total_cost_7d,
          COUNT(*)                                   AS run_count_7d
          FROM agent_runs
         WHERE started_at > NOW() - INTERVAL '7 days'
        """
    ) or {}
    sent = db.fetch_one(
        "SELECT COUNT(*) AS c FROM outreach_sent WHERE sent_at > NOW() - INTERVAL '7 days'"
    ) or {"c": 0}
    per_agent = db.fetch_all(
        """
        SELECT agent_name,
               COALESCE(SUM(cost_usd), 0)::numeric(12,4) AS total_cost,
               COUNT(*) AS runs
          FROM agent_runs
         WHERE started_at > NOW() - INTERVAL '7 days'
         GROUP BY agent_name
         ORDER BY total_cost DESC
        """
    )
    total = float(totals.get("total_cost_7d") or 0)
    sent_count = int(sent.get("c") or 0)
    avg = (total / sent_count) if sent_count > 0 else None
    return {
        "total_cost_7d": total,
        "sent_7d": sent_count,
        "avg_cost_per_sent": avg,
        "per_agent_7d": per_agent,
        "run_count_7d": int(totals.get("run_count_7d") or 0),
    }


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


def _recent_sent(limit: int = 50) -> list[dict[str, Any]]:
    # Includes full body + Writer rationale so the dashboard can show exactly
    # what went out (auto-approve mode: no manual review step).
    return db.fetch_all(
        """
        SELECT s.sent_at, s.opened_at, s.clicked_at, s.replied_at, s.bounced,
               s.signup_user_id,
               d.subject, d.body, d.rationale, d.cost_usd,
               t.full_name, t.email, t.title, t.company, t.linkedin_url,
               t.fit_score, t.fit_reason
          FROM outreach_sent s
          JOIN outreach_drafts d ON d.id = s.draft_id
          JOIN targets t ON t.id = s.target_id
         ORDER BY s.sent_at DESC
         LIMIT %s
        """,
        (limit,),
    )


def _sent_counts() -> dict[str, int]:
    """Totals of outbound emails for the Recent sends header and KPIs."""
    row = db.fetch_one(
        """
        SELECT
          COUNT(*) FILTER (WHERE s.sent_at > NOW() - INTERVAL '24 hours') AS sent_24h,
          COUNT(*) FILTER (WHERE s.sent_at > NOW() - INTERVAL '7 days')  AS sent_7d,
          COUNT(*) FILTER (WHERE s.sent_at > NOW() - INTERVAL '30 days') AS sent_30d,
          COUNT(*) AS sent_all_time,
          COUNT(*) FILTER (WHERE s.sent_at > NOW() - INTERVAL '24 hours'
                            AND d.approved_by = 'auto') AS auto_sent_24h,
          COUNT(*) FILTER (WHERE s.sent_at > NOW() - INTERVAL '7 days'
                            AND d.approved_by = 'auto') AS auto_sent_7d,
          COUNT(*) FILTER (WHERE d.approved_by = 'auto') AS auto_sent_all_time
          FROM outreach_sent s
          JOIN outreach_drafts d ON d.id = s.draft_id
        """
    )
    return row or {}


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
    out: dict[str, Any] = {}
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


@app.post("/drafts/approve_all")
def approve_all_drafts(user: str = Depends(_check_auth)):
    """Approve every pending draft in one shot."""
    db.execute(
        """
        UPDATE outreach_drafts
           SET status='approved', approved_by=%s, approved_at=NOW()
         WHERE status='pending'
        """,
        (user,),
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
    cost_kpis = _cost_kpis_7d()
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
        "cost_kpis_7d": {
            "total_cost_7d": cost_kpis["total_cost_7d"],
            "sent_7d": cost_kpis["sent_7d"],
            "avg_cost_per_sent": cost_kpis["avg_cost_per_sent"],
            "run_count_7d": cost_kpis["run_count_7d"],
            "per_agent_7d": [
                {"agent": r["agent_name"], "total_cost": float(r["total_cost"] or 0), "runs": int(r["runs"] or 0)}
                for r in cost_kpis["per_agent_7d"]
            ],
        },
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


# -------------------------------------------------------------------
# Daily report JSON endpoint (consumed by the n8n WhatsApp report workflow).
# Returns monthly (6 months) + daily (10 days) breakdown of our outreach metrics.
# -------------------------------------------------------------------
@app.get("/api/report/daily.json", response_class=JSONResponse)
def api_report_daily(_user: str = Depends(_check_auth)):
    from datetime import datetime, timezone

    months_rows = db.fetch_all("""
        SELECT to_char(date_trunc('month', sent_at), 'Mon YYYY') AS label,
               date_trunc('month', sent_at)::date AS bucket,
               COUNT(*)                                           AS sends,
               COUNT(*) FILTER (WHERE opened_at IS NOT NULL)      AS opens,
               COUNT(*) FILTER (WHERE clicked_at IS NOT NULL)     AS clicks,
               COUNT(*) FILTER (WHERE replied_at IS NOT NULL)     AS replies,
               COUNT(*) FILTER (WHERE signup_user_id IS NOT NULL) AS signups,
               COUNT(*) FILTER (WHERE bounced)                    AS bounces
          FROM outreach_sent
         WHERE sent_at >= date_trunc('month', NOW() - INTERVAL '6 months')
         GROUP BY date_trunc('month', sent_at)
         ORDER BY date_trunc('month', sent_at)
    """)
    month_costs = db.fetch_all("""
        SELECT date_trunc('month', started_at)::date AS bucket,
               COALESCE(SUM(cost_usd), 0) AS cost
          FROM agent_runs
         WHERE started_at >= date_trunc('month', NOW() - INTERVAL '6 months')
         GROUP BY date_trunc('month', started_at)
    """)
    month_cost_map = {r["bucket"]: float(r["cost"] or 0) for r in month_costs}

    days_rows = db.fetch_all("""
        SELECT to_char(sent_at::date, 'Dy DD Mon') AS label,
               sent_at::date AS bucket,
               COUNT(*)                                           AS sends,
               COUNT(*) FILTER (WHERE opened_at IS NOT NULL)      AS opens,
               COUNT(*) FILTER (WHERE clicked_at IS NOT NULL)     AS clicks,
               COUNT(*) FILTER (WHERE replied_at IS NOT NULL)     AS replies,
               COUNT(*) FILTER (WHERE signup_user_id IS NOT NULL) AS signups,
               COUNT(*) FILTER (WHERE bounced)                    AS bounces
          FROM outreach_sent
         WHERE sent_at >= (NOW() - INTERVAL '10 days')::date
         GROUP BY sent_at::date
         ORDER BY sent_at::date
    """)
    day_costs = db.fetch_all("""
        SELECT started_at::date AS bucket,
               COALESCE(SUM(cost_usd), 0) AS cost
          FROM agent_runs
         WHERE started_at >= (NOW() - INTERVAL '10 days')::date
         GROUP BY started_at::date
    """)
    day_cost_map = {r["bucket"]: float(r["cost"] or 0) for r in day_costs}

    def _pct(num, den):
        return round((num / den * 100), 1) if den else 0

    def _build_period(rows, cost_map):
        labels, sends_s, opens_s, open_pct_s = [], [], [], []
        click_s, click_pct_s, replies_s, reply_pct_s = [], [], [], []
        signups_s, signup_pct_s, cost_s, cps_s = [], [], [], []
        for r in rows:
            labels.append(r["label"])
            s = int(r["sends"] or 0)
            o = int(r["opens"] or 0)
            c = int(r["clicks"] or 0)
            rep = int(r["replies"] or 0)
            su = int(r["signups"] or 0)
            cost = float(cost_map.get(r["bucket"], 0))
            sends_s.append(s)
            opens_s.append(o);   open_pct_s.append(_pct(o, s))
            click_s.append(c);   click_pct_s.append(_pct(c, s))
            replies_s.append(rep); reply_pct_s.append(_pct(rep, s))
            signups_s.append(su); signup_pct_s.append(_pct(su, s))
            cost_s.append(round(cost, 3))
            cps_s.append(round((cost / s), 4) if s else 0)
        return {
            "labels": labels,
            "metrics": {
                "sends": sends_s,
                "opens": opens_s,  "open_pct": open_pct_s,
                "clicks": click_s, "click_pct": click_pct_s,
                "replies": replies_s, "reply_pct": reply_pct_s,
                "signups": signups_s, "signup_pct": signup_pct_s,
                "cost_usd": cost_s, "cost_per_send": cps_s,
            },
            "totals": {
                "sends": sum(sends_s), "opens": sum(opens_s),
                "clicks": sum(click_s), "replies": sum(replies_s),
                "signups": sum(signups_s),
                "cost_usd": round(sum(cost_s), 3),
            },
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "report_name": "CHAQT Outreach Daily Report",
        "monthly": _build_period(months_rows, month_cost_map),
        "daily": _build_period(days_rows, day_cost_map),
    }



@app.get("/api/report/daily.pdf")
def api_report_daily_pdf(_user: str = Depends(_check_auth)):
    """Shafea-style PDF daily report: monthly columns + daily columns.
    Delivered to WhatsApp via the n8n workflow."""
    from datetime import datetime, timezone
    from io import BytesIO
    from fastapi.responses import StreamingResponse
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    data = api_report_daily(_user=_user)  # reuse the JSON builder
    monthly = data["monthly"]
    daily = data["daily"]
    generated_at = data["generated_at"]

    def _pct(num, den):
        return f"{(num / den * 100):.1f}%" if den else "-"

    def _build_rows(section):
        labels = section["labels"]
        m = section["metrics"]
        t = section["totals"]
        sends_t = t.get("sends") or 0
        rows = []
        header = ["Metric", "Total"] + labels
        rows.append(header)
        def _row(name, arr, total_v, fmt=str):
            return [name, fmt(total_v)] + [fmt(v) for v in arr]
        rows.append(_row("Emails sent", m["sends"], t["sends"]))
        rows.append(_row("Opened", m["opens"], t["opens"]))
        rows.append(["Open rate", _pct(t["opens"], sends_t)] + [f"{v:.1f}%" if v else "-" for v in m["open_pct"]])
        rows.append(_row("Clicks", m["clicks"], t["clicks"]))
        rows.append(["Click rate", _pct(t["clicks"], sends_t)] + [f"{v:.1f}%" if v else "-" for v in m["click_pct"]])
        rows.append(_row("Replies", m["replies"], t["replies"]))
        rows.append(_row("Sign-ups", m["signups"], t["signups"]))
        rows.append(_row("Cost (USD)", m["cost_usd"], t["cost_usd"], fmt=lambda v: f"${v:.2f}"))
        return rows

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4),
                            leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Title", parent=styles["Title"], fontSize=16, spaceAfter=4)
    meta_style = ParagraphStyle("Meta", parent=styles["Normal"], fontSize=8, textColor=colors.grey, spaceAfter=10)
    heading_style = ParagraphStyle("Heading", parent=styles["Heading2"], fontSize=11, spaceBefore=6, spaceAfter=4)

    elements = [
        Paragraph("CHAQT Marketing Daily Report", title_style),
        Paragraph(f"Generated {generated_at} UTC", meta_style),
        Paragraph("Monthly comparison (last 6 months + current MTD)", heading_style),
    ]

    def _styled_table(rows):
        tbl = Table(rows, hAlign="LEFT", repeatRows=1)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a1a1a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("ALIGN", (1, 0), (-1, -1), "CENTER"),
            ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#333333")),
            ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#f0f0f0")),
            ("BACKGROUND", (1, 1), (1, -1), colors.HexColor("#fffbe6")),
            ("FONTNAME", (0, 1), (1, -1), "Helvetica-Bold"),
            ("ROWBACKGROUNDS", (2, 1), (-1, -1), [colors.white, colors.HexColor("#fafafa")]),
        ]))
        return tbl

    elements.append(_styled_table(_build_rows(monthly)))
    elements.append(Spacer(1, 8))
    elements.append(Paragraph("Daily breakdown (last 10 days)", heading_style))
    elements.append(_styled_table(_build_rows(daily)))

    doc.build(elements)
    buf.seek(0)

    filename = f"chaqt-report-{generated_at[:10]}.pdf"
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/", response_class=HTMLResponse)
def index(_user: str = Depends(_check_auth)):
    counts = _pipeline_counts()
    cost_kpis = _cost_kpis_7d()
    pending = _pending_drafts()
    sent = _recent_sent()
    sent_counts = _sent_counts()
    runs = _recent_runs()
    insights = _recent_insights()
    scouted = _recent_scouted()

    def kpi(label: str, value: Any, sub: str = "") -> str:
        sub_html = f"<div class='kpi-sub'>{sub}</div>" if sub else ""
        return f"<div class='kpi'><div class='kpi-val'>{value}</div><div class='kpi-lbl'>{label}</div>{sub_html}</div>"

    def esc(s: Any) -> str:
        if s is None:
            return ""
        return (str(s)
                .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    def nl2br(s: str) -> str:
        return esc(s).replace("\n", "<br/>")

    def fmt_money(x) -> str:
        if x is None:
            return "-"
        try:
            return f"${float(x):.3f}"
        except Exception:
            return "-"

    def render_draft(d):
        tags = (d.get("tags") or [])
        tag_html = " ".join(f"<span class='tag'>{esc(t)}</span>" for t in tags)
        linkedin = (
            f"<a href='{esc(d['linkedin_url'])}' target='_blank'>LinkedIn &rarr;</a>"
            if d.get("linkedin_url") else ""
        )
        return f"""
<article class='draft'>
  <div class='draft-head'>
    <div>
      <strong>{esc(d['full_name'] or '')}</strong>
      <span class='muted'> &middot; {esc(d.get('title') or '')} @ {esc(d.get('company') or '')}</span>
      <div class='muted small'>{esc(d.get('email'))} &middot; {esc(d.get('country') or '')} {linkedin}</div>
      <div class='tags'>{tag_html}</div>
    </div>
    <div class='fit'>Fit: <strong>{d.get('fit_score') or '-'}</strong>/10
      <div class='muted small'><strong>Why Scout picked them:</strong> {esc(d.get('fit_reason') or '')}</div>
    </div>
  </div>
  <div class='draft-meta muted small'><strong>Writer's rationale:</strong> {esc(d.get('rationale') or '')} &middot; cost to draft this: {fmt_money(d.get('cost_usd'))}</div>
  <div class='subject'><strong>Subject:</strong> {esc(d['subject'] or '')}</div>
  <div class='body'>{nl2br(d['body'] or '')}</div>
  <div class='actions'>
    <form method='post' action='/drafts/{d['id']}/approve' style='display:inline'>
      <button class='btn btn-approve' type='submit'>Approve &amp; queue to send</button>
    </form>
    <form method='post' action='/drafts/{d['id']}/reject' style='display:inline'>
      <input type='text' name='reason' placeholder='reason (optional)' />
      <button class='btn btn-reject' type='submit'>Reject</button>
    </form>
  </div>
</article>"""

    def render_sent(s):
        signals = []
        if s.get("opened_at"):      signals.append("<span class='sig ok'>opened</span>")
        if s.get("clicked_at"):     signals.append("<span class='sig ok'>clicked</span>")
        if s.get("replied_at"):     signals.append("<span class='sig great'>replied</span>")
        if s.get("signup_user_id"): signals.append("<span class='sig great'>SIGNED UP</span>")
        if s.get("bounced"):        signals.append("<span class='sig bad'>bounced</span>")
        why = esc((s.get("fit_reason") or "")[:140])
        body_html = nl2br(s.get("body") or "")
        rationale = esc(s.get("rationale") or "")
        linkedin = (
            f"<br/><a href='{esc(s['linkedin_url'])}' target='_blank' class='small'>LinkedIn &rarr;</a>"
            if s.get("linkedin_url") else ""
        )
        rationale_html = (
            f"<div class='muted small' style='margin-top:4px;'><strong>Writer rationale:</strong> {rationale}</div>"
            if rationale else ""
        )
        return (
            f"<tr><td>{s['sent_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td>{esc(s['full_name'])}<br/><span class='muted small'>{esc(s['email'])}</span>{linkedin}</td>"
            f"<td><strong>{esc(s['subject'])}</strong>"
            f"<details style='margin-top:6px;'>"
            f"<summary style='cursor:pointer;color:var(--accent);font-size:12px;'>&#9662; Show full email body</summary>"
            f"<div class='sent-body'>{body_html}</div>"
            f"<div class='muted small' style='margin-top:6px;'><strong>Why Scout picked them:</strong> {why}</div>"
            f"{rationale_html}"
            f"</details>"
            f"</td>"
            f"<td>{fmt_money(s.get('cost_usd'))}</td>"
            f"<td>{' '.join(signals) or '-'}</td></tr>"
        )

    def render_run(r):
        cost = fmt_money(r['cost_usd'])
        return (
            f"<tr><td>{r['started_at'].strftime('%m-%d %H:%M')}</td>"
            f"<td>{esc(r['agent_name'])}</td>"
            f"<td class='status status-{esc(r['status'])}'>{esc(r['status'])}</td>"
            f"<td>{cost}</td>"
            f"<td>{esc((r['summary'] or '')[:160])}</td></tr>"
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

    avg_s = fmt_money(cost_kpis["avg_cost_per_sent"]) if cost_kpis["avg_cost_per_sent"] is not None else "-"
    total_s = fmt_money(cost_kpis["total_cost_7d"])
    per_agent_html = "<table><thead><tr><th>Agent</th><th>Cost 7d</th><th>Runs 7d</th></tr></thead><tbody>" + "".join(
        f"<tr><td>{esc(r['agent_name'])}</td><td>{fmt_money(r['total_cost'])}</td><td>{r['runs']}</td></tr>"
        for r in cost_kpis["per_agent_7d"]
    ) + "</tbody></table>"

    html_doc = f"""<!doctype html>
<html lang='en'><head><meta charset='utf-8'/>
<title>CHAQT Agents</title>
<style>
  :root {{ --bg:#0e1116; --card:#161b22; --border:#2b313a; --text:#e5e9f0;
          --muted:#8a95a5; --accent:#88b1ff; --ok:#5fc07a; --great:#b17bff; --bad:#ff6b6b; }}
  * {{ box-sizing: border-box; }}
  body {{ background:var(--bg); color:var(--text); font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif; margin:0; }}
  header {{ padding:20px 28px; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; }}
  header h1 {{ margin:0; font-size:18px; color:var(--accent); }}
  main {{ padding:20px 28px; max-width:1280px; margin:0 auto; }}
  section {{ background:var(--card); border:1px solid var(--border); border-radius:10px; margin-bottom:20px; padding:18px; }}
  section h2 {{ margin:0 0 12px 0; font-size:13px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; }}

  .kpis {{ display:grid; grid-template-columns:repeat(8,1fr); gap:12px; }}
  .sent-body {{ padding:10px; background:#0e1116; border-radius:6px; margin-top:6px; white-space:pre-wrap; font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace; color:#c5cad3; }}
  details summary {{ list-style:none; outline:none; }}
  details summary::-webkit-details-marker {{ display:none; }}
  .kpi {{ background:var(--card); padding:14px; border:1px solid var(--border); border-radius:10px; }}
  .kpi-val {{ font-size:22px; font-weight:600; color:var(--accent); }}
  .kpi-lbl {{ font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; margin-top:4px; }}
  .kpi-sub {{ font-size:11px; color:var(--muted); margin-top:3px; }}

  .draft {{ border:1px solid var(--border); border-radius:8px; padding:14px; margin-bottom:12px; background:#111621; }}
  .draft-head {{ display:flex; justify-content:space-between; gap:16px; margin-bottom:8px; }}
  .fit {{ text-align:right; min-width:220px; }}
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
  .sig.great {{ background:rgba(177,123,255,.20); color:var(--great); font-weight:600; }}
  .sig.bad {{ background:rgba(255,107,107,.15); color:var(--bad); }}
  .sev-5 td, .sev-4 td {{ background:rgba(255,107,107,.05); }}
  .cost-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
</style></head>
<body>
<header><h1>CHAQT Agents &middot; stakeholder view</h1></header>
<main>

  <section>
    <h2>Acquisition pipeline &middot; last 7 days</h2>
    <div class='kpis'>
      {kpi("New targets", counts.get("new_targets",0))}
      {kpi("Pending review", counts.get("pending_drafts",0))}
      {kpi("Approved queue", counts.get("approved_drafts",0))}
      {kpi("Auto-sent 24h", sent_counts.get("auto_sent_24h",0), "no manual approval")}
      {kpi("Sent 7d", counts.get("sent_7d",0))}
      {kpi("Opened 7d", counts.get("opened_7d",0))}
      {kpi("Replied 7d", counts.get("replied_7d",0))}
      {kpi("Sign-ups", counts.get("signups",0))}
    </div>
  </section>

  <section>
    <h2>Cost &amp; efficiency &middot; last 7 days</h2>
    <div class='cost-grid'>
      <div>
        <div class='kpis' style='grid-template-columns:1fr 1fr;'>
          {kpi("Total cost 7d", total_s, "all agent runs")}
          {kpi("Avg cost / sent email", avg_s, f"over {cost_kpis['sent_7d']} sends")}
        </div>
      </div>
      <div>{per_agent_html}</div>
    </div>
  </section>

  <section>
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px;">
      <h2 style="margin:0;">Pending drafts &middot; {counts.get("pending_drafts",0)} waiting</h2>
      <form method='post' action='/drafts/approve_all' style='margin:0'
            onsubmit='return confirm("Approve ALL {counts.get("pending_drafts",0)} pending drafts? This will queue them all to send.");'>
        <button class='btn btn-approve' type='submit'
                {"disabled" if not counts.get("pending_drafts",0) else ""}>
          &#10003; Approve ALL pending
        </button>
      </form>
    </div>
    {''.join(render_draft(d) for d in pending) or "<div class='muted'>No pending drafts. Give the Scout + Writer a few minutes to run.</div>"}
  </section>

  <section>
    <h2>Recent sends &middot; <span style='color:var(--accent);'>{sent_counts.get('sent_24h',0)} today</span> <span class='muted small'>({sent_counts.get('auto_sent_24h',0)} auto)</span> &middot; {sent_counts.get('sent_7d',0)} last 7d <span class='muted small'>({sent_counts.get('auto_sent_7d',0)} auto)</span> &middot; {sent_counts.get('sent_30d',0)} last 30d &middot; {sent_counts.get('sent_all_time',0)} all time</h2>
    <table><thead><tr><th>Sent</th><th>Recipient</th><th>Subject &amp; Why</th><th>Cost</th><th>Signals</th></tr></thead>
    <tbody>{''.join(render_sent(s) for s in sent) or "<tr><td colspan=5 class='muted'>no sends yet</td></tr>"}</tbody></table>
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
