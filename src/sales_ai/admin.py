"""Password-protected Admin & Executive Dashboard (`/admin`).

Provides:
- CEO & EOD Reports (CEO daily briefs, closer EOD scorecards, commission ledger, pipeline buckets)
- Guided Setup (1-click Slack App Manifest, Close auto-discovery, Fathom test, Pilot mode toggle)
- Team Onboarding (1-click import from Close + Slack matched by email, toggles, voice.md)
- Approvals & Live AI Sandbox (inline edit/approve/reject/snooze + sample call tester)
- Playbooks (Close ID dropdown mapper + validated YAML/Markdown editors)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, quote

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from sales_ai.approvals import queue
from sales_ai.compaction.pipeline import compact
from sales_ai.config import Commissions, Manager, Matrix, Rep, Roster, Workflows
from sales_ai.db.models import ApprovalItem, CommissionPayout, EodReport, ScheduledJob, utcnow
from sales_ai.deps import Deps
from sales_ai.env_store import mask_secret, update_env
from sales_ai.schemas.webhooks import FathomMeeting
from sales_ai.workflows import reporting

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
STATIC_FILES = [
    ("playbooks/workflows.yaml", "Workflows & Close IDs", Workflows),
    ("playbooks/commissions.yaml", "Commission Rules", Commissions),
    ("resources/matrix.yaml", "Resource Matrix", Matrix),
    ("skills/message_writing.md", "Skill: Message Writing", None),
    ("skills/resource_picking.md", "Skill: Resource Picking", None),
    ("reps/roster.yaml", "Roster (Raw YAML)", Roster),
]
VALIDATORS = {path: model for path, _, model in STATIC_FILES if model is not None}

SAMPLE_TRANSCRIPT = [
    {"timestamp": "00:00:12", "speaker": {"display_name": "Closer"},
     "text": "Thanks for hopping on Sam. What made you book this call today?"},
    {"timestamp": "00:00:25", "speaker": {"display_name": "Sam"},
     "text": "Honestly I am still closing every deal myself and our revenue is unpredictable."},
    {"timestamp": "00:01:10", "speaker": {"display_name": "Closer"},
     "text": "Got it. Our Growth package is $6,000 total, $1,500 deposit today and $1,500 over 3 months."},
    {"timestamp": "00:01:30", "speaker": {"display_name": "Sam"},
     "text": "Price feels steep right now, I need to see how fast we make it back before committing."},
    {"timestamp": "00:01:55", "speaker": {"display_name": "Closer"},
     "text": "Totally fair. Let me send you our 3-minute ROI breakdown and we can reconnect Thursday."},
]

CSS = """
:root{--bg:#f4f6f9;--card:#fff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--accent:#2563eb;--ok:#166534;--okbg:#dcfce7;--warn:#92400e;--warnbg:#fef3c7;--err:#991b1b;--errbg:#fee2e2}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1160px;margin:0 auto;padding:24px;color:var(--ink);background:var(--bg);line-height:1.45}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 20px;margin-bottom:20px}
.brand{display:flex;align-items:center;gap:10px}
.brand h1{font-size:18px;margin:0;letter-spacing:-0.01em}
nav{display:flex;flex-wrap:wrap;gap:6px}
nav a{padding:7px 12px;border-radius:8px;text-decoration:none;color:var(--muted);font-weight:500;font-size:14px}
nav a:hover{background:#f1f5f9;color:var(--ink)}
nav a.active{background:var(--ink);color:#fff}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}
.card h2{font-size:16px;margin:0 0 10px}
.card h3{font-size:14px;margin:14px 0 8px;color:#334155}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.kpi .label{font-size:12px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:0.03em}
.kpi .val{font-size:24px;font-weight:700;margin-top:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
label{display:block;font-size:12px;font-weight:600;color:#334155;margin-bottom:4px}
input,select,textarea{width:100%;padding:8px 10px;border:1px solid #cbd5e1;border-radius:8px;font:inherit;font-size:14px;background:#fff}
textarea{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;min-height:320px}
textarea.sm{min-height:110px;font-family:inherit}
button,.btn{display:inline-block;background:var(--ink);color:#fff;border:0;border-radius:8px;padding:8px 14px;cursor:pointer;font-weight:500;font-size:13px;text-decoration:none}
button.primary,.btn.primary{background:var(--accent)}
button.secondary,.btn.secondary{background:#e2e8f0;color:var(--ink)}
button.danger{background:#dc2626}
button.sm,.btn.sm{padding:5px 10px;font-size:12px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:0.03em}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;background:#e2e8f0;color:#334155}
.pill.ok{background:var(--okbg);color:var(--ok)}
.pill.warn{background:var(--warnbg);color:var(--warn)}
.pill.err{background:var(--errbg);color:var(--err)}
.msg{padding:11px 14px;border-radius:10px;margin-bottom:14px;font-size:14px;font-weight:500}
.msg.ok{background:var(--okbg);color:var(--ok)}
.msg.err{background:var(--errbg);color:var(--err)}
pre{background:#f8fafc;border:1px solid var(--line);padding:12px;border-radius:8px;overflow-x:auto;font-size:13px;white-space:pre-wrap;margin:6px 0}
.muted{color:var(--muted);font-size:13px}
details summary{cursor:pointer;font-weight:600;font-size:14px;color:var(--accent)}
"""


def _esc(s: object) -> str:
    return html.escape("" if s is None else str(s))


def _usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "sales.dewy.ch"
    return f"{proto}://{host}".rstrip("/")


def slack_manifest_yaml(base_url: str) -> str:
    events_url = f"{base_url}/slack/events"
    return f"""display_information:
  name: Closer Co-Pilot
  description: Post-call drafts, follow-up approvals, and CEO daily briefs.
  background_color: "#0f172a"
features:
  bot_user:
    display_name: Closer Co-Pilot
    always_online: true
  slash_commands:
    - command: /deal
      url: {events_url}
      description: Log a deposit, closed-won deal, or clawback for manager approval
      usage_hint: "deposit|won <lead_id> <amount_usd> [opportunity_id]"
oauth_config:
  scopes:
    bot:
      - chat:write
      - commands
      - im:write
      - im:read
      - im:history
      - users:read
      - users:read.email
      - channels:read
      - groups:read
settings:
  interactivity:
    is_enabled: true
    request_url: {events_url}
  org_deploy_enabled: false
  socket_mode_enabled: false
"""


SESSION_COOKIE = "sales_ai_session"
SESSION_TTL_SECONDS = 7 * 86400
AUTH_WINDOW_SECONDS = 300
AUTH_MAX_FAILURES = 10
_AUTH_FAILURES: dict[str, list[float]] = defaultdict(list)


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate_limit(request: Request) -> None:
    now = time.monotonic()
    ip = _client_ip(request)
    recent = [t for t in _AUTH_FAILURES.get(ip, []) if now - t < AUTH_WINDOW_SECONDS]
    _AUTH_FAILURES[ip] = recent
    if len(recent) >= AUTH_MAX_FAILURES:
        raise HTTPException(429, "Too many failed login attempts. Try again in 5 minutes.")


def _record_auth_failure(request: Request) -> None:
    _AUTH_FAILURES[_client_ip(request)].append(time.monotonic())


def _make_session_token(password: str, now: int | None = None) -> str:
    exp = int(now if now is not None else time.time()) + SESSION_TTL_SECONDS
    msg = f"admin:{exp}".encode()
    sig = hmac.new(password.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify_session_token(token: str, password: str) -> bool:
    if not token or not password or "." not in token:
        return False
    exp_s, _, sig = token.partition(".")
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(password.encode("utf-8"), f"admin:{exp}".encode(), hashlib.sha256).hexdigest()
    return secrets.compare_digest(sig, expected)


def _is_authenticated(request: Request, password: str) -> bool:
    if _verify_session_token(request.cookies.get(SESSION_COOKIE, ""), password):
        return True
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return secrets.compare_digest(auth[7:].strip(), password)
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode("utf-8")
            _, _, given = decoded.partition(":")
            return secrets.compare_digest(given, password)
        except Exception:
            return False
    return False


def _check_same_origin(request: Request) -> None:
    sfs = request.headers.get("sec-fetch-site", "").lower()
    if sfs and sfs not in ("same-origin", "none"):
        raise HTTPException(403, "Cross-site request blocked")
    base = _base_url(request)
    origin = request.headers.get("origin", "").rstrip("/")
    if origin and origin != base:
        raise HTTPException(403, "Origin mismatch")
    if not origin:
        referer = request.headers.get("referer", "")
        if referer and not referer.startswith(base + "/") and referer != base:
            raise HTTPException(403, "Referer mismatch")


def check_admin_auth(request: Request, password: str, allow_empty: bool = False) -> None:
    if not password:
        if allow_empty:
            return
        raise HTTPException(503, "Admin UI disabled: set ADMIN_PASSWORD in .env")
    _check_rate_limit(request)
    if _is_authenticated(request, password):
        if request.method == "POST":
            _check_same_origin(request)
        return
    if request.headers.get("authorization") or request.cookies.get(SESSION_COOKIE):
        _record_auth_failure(request)
    raise HTTPException(401, "Admin auth required", headers={"WWW-Authenticate": 'Basic realm="Sales AI Admin"'})


async def _form(request: Request) -> dict[str, str]:
    raw = (await request.body()).decode("utf-8")
    return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}


def _editable_files(deps: Deps) -> list[tuple[str, str]]:
    files = [(p, label) for p, label, _ in STATIC_FILES]
    for rep in deps.ws.roster.reps:
        files.append((rep.voice_file, f"Voice: {rep.name}"))
    return files


def _resolve_workspace_file(deps: Deps, rel: str) -> Path:
    allowed = {p for p, _ in _editable_files(deps)}
    if rel not in allowed:
        raise HTTPException(400, f"File not editable: {rel}")
    root = deps.ws.root.resolve()
    target = (root / rel).resolve()
    if root not in target.parents:
        raise HTTPException(400, "Invalid path")
    return target


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s[:36] or "closer"


def _page(deps: Deps, tab: str, body: str, msg: str = "", err: str = "") -> HTMLResponse:
    s = deps.settings
    pilot = ('<span class="pill warn">PILOT DRAFT-ONLY</span>' if s.pilot_draft_only
             else '<span class="pill ok">LIVE SENDS ON</span>')
    tabs = [
        ("reports", "CEO & EOD Reports"),
        ("setup", "Setup"),
        ("team", "Team"),
        ("approvals", "Approvals"),
        ("playbooks", "Playbooks"),
    ]
    nav = "".join(
        f'<a href="/admin?tab={k}" class="{"active" if tab == k else ""}">{label}</a>'
        for k, label in tabs
    )
    banner = ""
    if msg:
        banner += f'<div class="msg ok">{_esc(msg)}</div>'
    if err:
        banner += f'<div class="msg err">{_esc(err)}</div>'
    doc = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Closer Co-Pilot</title><style>{CSS}</style></head><body>
<header>
  <div class="brand"><h1>Closer Co-Pilot</h1>{pilot}</div>
  <nav>{nav}<form method="post" action="/admin/logout" style="display:inline;margin-left:6px"><button class="secondary sm" type="submit">Sign Out</button></form></nav>
</header>
{banner}{body}</body></html>"""
    return HTMLResponse(doc)


def _setup_ready(deps: Deps) -> bool:
    s = deps.settings
    return bool(s.close_api_key and s.slack_bot_token.removeprefix("xoxb-"))


async def _render_reports(deps: Deps, selected_date: str | None) -> str:
    async with deps.sessions() as s:
        briefs = (await s.scalars(
            select(EodReport).where(EodReport.report_type == "ceo_brief")
            .order_by(EodReport.report_date.desc()).limit(14)
        )).all()
        report_date = selected_date or (briefs[0].report_date if briefs else utcnow().date().isoformat())
        eods = (await s.scalars(
            select(EodReport).where(EodReport.report_type == "rep_eod", EodReport.report_date == report_date)
        )).all()
        all_payouts = (await s.scalars(
            select(CommissionPayout).order_by(CommissionPayout.created_at.desc())
        )).all()
        payouts = all_payouts[:50]
        touches = (await s.scalars(
            select(ScheduledJob).where(ScheduledJob.job_type == "followup_touch", ScheduledJob.status == "pending")
        )).all()
        pending_count = len((await s.scalars(
            select(ApprovalItem.id).where(ApprovalItem.status == "pending")
        )).all())

    deposits_cents = sum(p.deal_amount_cents for p in all_payouts if p.event_type == "deposit")
    won_cents = sum(p.deal_amount_cents for p in all_payouts if p.event_type == "closed_won")
    clawback_cents = sum(p.deal_amount_cents for p in all_payouts if p.event_type == "clawback")
    net_payouts = sum(p.payout_cents for p in all_payouts)

    buckets: dict[str, set[str]] = {}
    for j in touches:
        buckets.setdefault(j.payload_json.get("bucket", "other"), set()).add(j.payload_json.get("lead_id", ""))

    active_brief = next((b for b in briefs if b.report_date == report_date), None)
    date_links = " ".join(
        f'<a class="pill" style="text-decoration:none;{"background:#0f172a;color:#fff" if b.report_date == report_date else ""}" '
        f'href="/admin?tab=reports&date={quote(b.report_date)}">{_esc(b.report_date)}</a>'
        for b in briefs
    )
    brief_html = (
        f'<pre>{_esc(active_brief.notes_text or "Empty brief")}</pre>'
        if active_brief else
        '<p class="muted">No CEO brief generated for this date yet. Click "Generate Brief Now" to build one from live Close + SQLite data.</p>'
    )

    eod_rows = "".join(
        f"<tr><td><b>{_esc(e.rep_slug)}</b></td>"
        f"<td>{e.metrics_json.get('meetings_scheduled', 0)}</td>"
        f"<td>{e.metrics_json.get('meetings_completed', 0)}</td>"
        f"<td>{e.metrics_json.get('meetings_canceled', 0)}</td>"
        f"<td>{e.metrics_json.get('call_cards', 0)}</td>"
        f"<td>{e.metrics_json.get('sends_approved', 0)}</td>"
        f"<td>{e.metrics_json.get('approvals_pending', 0)}</td>"
        f"<td>{_esc(e.notes_text or '-')}</td></tr>"
        for e in eods
    )
    payout_rows = "".join(
        f"<tr><td>{_esc(p.created_at.strftime('%Y-%m-%d'))}</td><td>{_esc(p.rep_slug)}</td>"
        f"<td><code>{_esc(p.lead_id)}</code></td><td><span class=\"pill\">{_esc(p.event_type)}</span></td>"
        f"<td>{_usd(p.deal_amount_cents)}</td><td>{p.rate_percent}%</td>"
        f"<td><b>{_usd(p.payout_cents)}</b></td><td>{_esc(p.payout_status)}</td></tr>"
        for p in payouts
    )
    bucket_pills = " ".join(
        f'<span class="pill">{_esc(k.replace("_", " "))}: <b>{len(v)}</b></span>'
        for k, v in sorted(buckets.items())
    ) or '<span class="muted">No active follow-up cadences yet.</span>'

    return f"""
<div class="kpis">
  <div class="kpi"><div class="label">Closed Won</div><div class="val">{_usd(won_cents)}</div></div>
  <div class="kpi"><div class="label">Deposits</div><div class="val">{_usd(deposits_cents)}</div></div>
  <div class="kpi"><div class="label">Clawbacks</div><div class="val">{_usd(clawback_cents)}</div></div>
  <div class="kpi"><div class="label">Net Commissions</div><div class="val">{_usd(net_payouts)}</div></div>
  <div class="kpi"><div class="label">Pending Approvals</div><div class="val">{pending_count}</div></div>
</div>
<div class="card">
  <div class="row" style="justify-content:space-between;margin-bottom:10px">
    <div><h2 style="margin:0">CEO Daily Brief ({_esc(report_date)})</h2><div style="margin-top:6px">{date_links}</div></div>
    <form method="post" action="/admin/generate-brief"><button class="primary" type="submit">Generate Brief Now</button></form>
  </div>
  {brief_html}
</div>
<div class="card">
  <h2>Follow-Up Pipeline Buckets</h2>
  <div class="row">{bucket_pills}</div>
</div>
<div class="card">
  <h2>Closer EOD Scorecards ({_esc(report_date)})</h2>
  <table><thead><tr>
    <th>Closer</th><th>Booked</th><th>Completed</th><th>Canceled</th><th>Call Cards</th><th>Sent</th><th>Pending</th><th>Rep Note</th>
  </tr></thead><tbody>{eod_rows or '<tr><td colspan="8" class="muted">No EOD scorecards recorded for this date yet.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <h2>Commission Ledger (Append-Only)</h2>
  <table><thead><tr>
    <th>Date</th><th>Closer</th><th>Lead</th><th>Event</th><th>Deal</th><th>Rate</th><th>Payout</th><th>Status</th>
  </tr></thead><tbody>{payout_rows or '<tr><td colspan="8" class="muted">No commission payouts recorded yet.</td></tr>'}</tbody></table>
</div>"""


async def _render_setup(deps: Deps, request: Request) -> str:
    s = deps.settings
    base = _base_url(request)
    manifest = slack_manifest_yaml(base)
    manifest_url = f"https://api.slack.com/apps?new_app=1&manifest_yaml={quote(manifest)}"

    slack_ok = bool(s.slack_bot_token.removeprefix("xoxb-") and s.slack_signing_secret)
    close_ok = bool(s.close_api_key)
    fathom_ok = bool(s.fathom_api_key)
    llm_ok = bool(s.llm_api_key)

    def badge(ok: bool, label_ok: str = "Connected", label_no: str = "Needs setup") -> str:
        return f'<span class="pill {"ok" if ok else "warn"}">{label_ok if ok else label_no}</span>'

    # Fetch live Slack channels for dropdowns when Slack is connected
    channels: list[tuple[str, str]] = []
    if slack_ok:
        try:
            resp = await deps.slack.conversations_list(types="public_channel,private_channel", limit=200)
            channels = sorted((c["id"], f'#{c["name"]}') for c in resp.get("channels", []))
        except Exception:
            channels = []

    def ch_select(name: str, current: str) -> str:
        if not channels:
            return f'<input name="{name}" value="{_esc(current)}" placeholder="C01234567 (save Slack token to load dropdown)">'
        opts = ['<option value="">-- Select channel --</option>']
        for cid, label in channels:
            sel = " selected" if cid == current else ""
            opts.append(f'<option value="{_esc(cid)}"{sel}>{_esc(label)} ({_esc(cid)})</option>')
        return f'<select name="{name}">{"".join(opts)}</select>'

    return f"""
<div class="card">
  <h2>Setup Checklist</h2>
  <div class="row">
    <div>1. Slack Bot {badge(slack_ok)}</div>
    <div>2. Close CRM {badge(close_ok)}</div>
    <div>3. Fathom {badge(fathom_ok)}</div>
    <div>4. AI Model ({_esc(s.llm_model_closer)}) {badge(llm_ok)}</div>
  </div>
</div>

<div class="card">
  <h2>1. Connect Slack Bot (2-Minute Setup) {badge(slack_ok)}</h2>
  <p class="muted">Click the button below to create the pre-configured Slack app in your workspace. Then install it and paste the Bot Token and Signing Secret here.</p>
  <p><a class="btn primary" href="{manifest_url}" target="_blank" rel="noopener">1-Click Create Slack App from Manifest</a></p>
  <form method="post" action="/admin/setup/slack">
    <div class="grid">
      <div><label>Bot User OAuth Token ({_esc(mask_secret(s.slack_bot_token))})</label>
        <input name="slack_bot_token" type="password" placeholder="xoxb-... (leave blank to keep current)"></div>
      <div><label>Signing Secret ({_esc(mask_secret(s.slack_signing_secret))})</label>
        <input name="slack_signing_secret" type="password" placeholder="Leave blank to keep current"></div>
      <div><label>CEO Daily Brief Channel</label>{ch_select("slack_ceo_channel_id", s.slack_ceo_channel_id)}</div>
      <div><label>Manager / PM Approvals Channel</label>{ch_select("slack_pm_channel_id", s.slack_pm_channel_id)}</div>
    </div>
    <p class="row" style="margin-top:12px">
      <button type="submit">Save &amp; Test Slack</button>
    </p>
  </form>
  <details style="margin-top:10px"><summary>View Slack Manifest YAML</summary><pre>{_esc(manifest)}</pre></details>
</div>

<div class="card">
  <h2>2. Connect Close CRM {badge(close_ok)}</h2>
  <p class="muted">Paste a Close API key (Settings &rarr; Developer &rarr; API Keys). We automatically detect your Org ID, users, statuses, and custom fields.</p>
  <form method="post" action="/admin/setup/close">
    <div class="grid">
      <div><label>Close API Key ({_esc(mask_secret(s.close_api_key))})</label>
        <input name="close_api_key" type="password" placeholder="api_... (leave blank to keep current)"></div>
      <div><label>Close Org ID (auto-detected)</label>
        <input name="close_org_id" value="{_esc(s.close_org_id)}" placeholder="orga_..."></div>
      <div><label>Close Webhook Secret ({_esc(mask_secret(s.close_webhook_secret))})</label>
        <input name="close_webhook_secret" type="password" placeholder="Auto-filled when you register webhook"></div>
    </div>
    <p class="row" style="margin-top:12px"><button type="submit">Save &amp; Test Close</button></p>
  </form>
  <div class="row" style="margin-top:10px">
    <form method="post" action="/admin/setup/close-webhook">
      <button class="secondary" type="submit">{"Re-register" if s.close_webhook_secret else "1-Click Register"} Close Webhook ({_esc(base)}/webhooks/close)</button>
    </form>
    {badge(bool(s.close_webhook_secret), "Webhook Registered", "Webhook Not Set")}
    <form method="post" action="/admin/setup/close-fields">
      <button class="secondary" type="submit">1-Click Create Missing Follow-Up Fields in Close</button>
    </form>
  </div>
</div>

<div class="card">
  <h2>3. Connect Fathom {badge(fathom_ok)}</h2>
  <p class="muted">In Fathom Settings &rarr; API / Webhooks, create a webhook for <b>New Meeting Content Ready</b> pointing to: <code>{_esc(base)}/webhooks/fathom</code></p>
  <form method="post" action="/admin/setup/fathom">
    <div class="grid">
      <div><label>Fathom API Key ({_esc(mask_secret(s.fathom_api_key))})</label>
        <input name="fathom_api_key" type="password" placeholder="Leave blank to keep current"></div>
      <div><label>Fathom Webhook Secret ({_esc(mask_secret(s.fathom_webhook_secret))})</label>
        <input name="fathom_webhook_secret" type="password" placeholder="whsec_... (leave blank to keep current)"></div>
    </div>
    <p class="row" style="margin-top:12px"><button type="submit">Save &amp; Test Fathom</button></p>
  </form>
</div>

<div class="card">
  <h2>4. Safety &amp; AI Settings</h2>
  <form method="post" action="/admin/setup/safety">
    <div class="grid">
      <div><label>Global Pilot Mode</label>
        <select name="pilot_draft_only">
          <option value="true" {"selected" if s.pilot_draft_only else ""}>Pilot Draft-Only (blocks all outbound Close sends)</option>
          <option value="false" {"selected" if not s.pilot_draft_only else ""}>Live Sends Enabled (respects per-closer pilot toggle)</option>
        </select></div>
      <div><label>Closer Model</label><input name="llm_model_closer" value="{_esc(s.llm_model_closer)}"></div>
      <div><label>PM / CEO Brief Model</label><input name="llm_model_pm" value="{_esc(s.llm_model_pm)}"></div>
    </div>
    <p style="margin-top:12px"><button type="submit">Save Settings</button></p>
  </form>
</div>"""


async def _render_team(deps: Deps, discover: bool) -> str:
    roster = deps.ws.roster
    existing_emails = {r.email.lower() for r in roster.reps}
    existing_mgr_slack = {m.slack_user_id for m in roster.managers}

    import_html = ""
    if discover:
        close_users, slack_users, errs = [], [], []
        if deps.settings.close_api_key:
            try:
                close_users = await deps.close.list_users()
            except Exception as e:
                errs.append(f"Close users: {e}")
        else:
            errs.append("Connect Close in Setup to pull Close users.")
        if deps.settings.slack_bot_token.removeprefix("xoxb-"):
            try:
                resp = await deps.slack.users_list()
                slack_users = [u for u in resp.get("members", []) if not u.get("deleted") and not u.get("is_bot")]
            except Exception as e:
                errs.append(f"Slack users: {e}")
        else:
            errs.append("Connect Slack in Setup to pull Slack users.")

        slack_by_email = {
            (u.get("profile", {}).get("email") or "").lower(): u
            for u in slack_users if u.get("profile", {}).get("email")
        }
        close_by_email = {
            (u.get("email") or "").lower(): u for u in close_users if u.get("email")
        }
        all_emails = sorted(set(close_by_email) | set(slack_by_email))
        rows = []
        for email in all_emails:
            cu = close_by_email.get(email, {})
            su = slack_by_email.get(email, {})
            name = (f"{cu.get('first_name', '')} {cu.get('last_name', '')}".strip()
                    or su.get("real_name") or su.get("name") or email.split("@")[0])
            cid = cu.get("id", "")
            sid = su.get("id", "")
            tz = su.get("tz") or "America/New_York"
            slug = _slugify(name)
            btns = []
            if email in existing_emails:
                btns.append('<span class="pill ok">Closer</span>')
            elif sid:
                label = "Import Closer" if cid else "Import Closer (Slack Pilot)"
                btns.append(
                    f'<form method="post" action="/admin/add-closer" style="display:inline">'
                    f'<input type="hidden" name="slug" value="{_esc(slug)}">'
                    f'<input type="hidden" name="name" value="{_esc(name)}">'
                    f'<input type="hidden" name="email" value="{_esc(email)}">'
                    f'<input type="hidden" name="close_user_id" value="{_esc(cid or "pilot_unlinked")}">'
                    f'<input type="hidden" name="slack_user_id" value="{_esc(sid)}">'
                    f'<input type="hidden" name="timezone" value="{_esc(tz)}">'
                    f'<input type="hidden" name="eod_hour_local" value="17">'
                    f'<input type="hidden" name="pilot_draft_only" value="true">'
                    f'<button class="primary sm" type="submit">{label}</button></form>'
                )
            else:
                btns.append('<span class="muted">Needs Slack email match</span>')
            if sid and sid not in existing_mgr_slack:
                btns.append(
                    f' <form method="post" action="/admin/add-manager" style="display:inline">'
                    f'<input type="hidden" name="slug" value="{_esc(slug)}">'
                    f'<input type="hidden" name="name" value="{_esc(name)}">'
                    f'<input type="hidden" name="slack_user_id" value="{_esc(sid)}">'
                    f'<button class="secondary sm" type="submit">Add Manager</button></form>'
                )
            rows.append(
                f"<tr><td><b>{_esc(name)}</b><br><small>{_esc(email)}</small></td>"
                f"<td><code>{_esc(cid or '-')}</code></td><td><code>{_esc(sid or '-')}</code></td>"
                f"<td>{_esc(tz)}</td><td>{''.join(btns)}</td></tr>"
            )
        err_note = "".join(f'<div class="msg err">{_esc(e)}</div>' for e in errs)
        import_html = (
            f"{err_note}<table><thead><tr><th>Person</th><th>Close ID</th><th>Slack ID</th><th>Timezone</th><th>Action</th></tr></thead>"
            f"<tbody>{''.join(rows) or '<tr><td colspan=5 class=muted>No users found.</td></tr>'}</tbody></table>"
        )

    mgr_rows = "".join(
        f"<tr><td><b>{_esc(m.name)}</b></td><td><code>{_esc(m.slug)}</code></td><td><code>{_esc(m.slack_user_id)}</code></td>"
        f'<td><form method="post" action="/admin/remove-manager" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(m.slug)}">'
        f'<button class="danger sm" type="submit">Remove</button></form></td></tr>'
        for m in roster.managers
    )
    rep_rows = "".join(
        f"<tr><td><b>{_esc(r.name)}</b><br><small>{_esc(r.email)}</small></td>"
        f"<td><code>{_esc(r.close_user_id)}</code><br><code>{_esc(r.slack_user_id)}</code></td>"
        f"<td>{_esc(r.timezone)} ({r.eod_hour_local}:00)</td>"
        f'<td><form method="post" action="/admin/toggle-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}"><input type="hidden" name="field" value="pilot_draft_only">'
        f'<button class="sm {"secondary" if r.pilot_draft_only else "primary"}" type="submit">'
        f'{"Pilot Draft-Only" if r.pilot_draft_only else "Live Sends"}</button></form> '
        f'<form method="post" action="/admin/toggle-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}"><input type="hidden" name="field" value="active">'
        f'<button class="sm {"secondary" if not r.active else ""}" type="submit">'
        f'{"Active" if r.active else "Paused"}</button></form> '
        f'<form method="post" action="/admin/remove-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}">'
        f'<button class="danger sm" type="submit">Remove</button></form></td>'
        f'<td><a class="btn secondary sm" href="/admin?tab=playbooks&file={quote(r.voice_file)}">Edit voice.md</a></td></tr>'
        for r in roster.reps
    )
    return f"""
<div class="card">
  <div class="row" style="justify-content:space-between;margin-bottom:10px">
    <div><h2 style="margin:0">1-Click Team Import (Close + Slack)</h2>
      <p class="muted" style="margin:4px 0 0">Pulls your Close and Slack rosters and matches people by email so you never copy IDs by hand.</p></div>
    <a class="btn primary" href="/admin?tab=team&discover=1">Load Users from Close &amp; Slack</a>
  </div>
  {import_html}
</div>
<div class="card">
  <h2>Closers</h2>
  <table><thead><tr><th>Closer</th><th>Close / Slack ID</th><th>EOD</th><th>Controls</th><th>Voice</th></tr></thead>
  <tbody>{rep_rows or '<tr><td colspan="5" class="muted">No closers yet.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <h2>Managers (Revenue Approvers)</h2>
  <table><thead><tr><th>Name</th><th>Slug</th><th>Slack ID</th><th>Action</th></tr></thead>
  <tbody>{mgr_rows or '<tr><td colspan="4" class="muted">No managers yet.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <details><summary>Manual fallback: Add Closer or Manager by hand</summary>
  <h3>Add Closer</h3>
  <form method="post" action="/admin/add-closer"><div class="grid">
    <div><label>Slug</label><input name="slug" required pattern="[a-z0-9][a-z0-9_-]+"></div>
    <div><label>Full Name</label><input name="name" required></div>
    <div><label>Email</label><input name="email" type="email" required></div>
    <div><label>Close User ID</label><input name="close_user_id" placeholder="user_..." required></div>
    <div><label>Slack User ID</label><input name="slack_user_id" placeholder="U..." required></div>
    <div><label>Timezone</label><input name="timezone" value="America/New_York" required></div>
    <div><label>EOD Hour</label><input name="eod_hour_local" type="number" value="17" min="0" max="23" required></div>
    <div><label>Pilot Draft Only</label><select name="pilot_draft_only"><option value="true" selected>Yes</option><option value="false">No</option></select></div>
  </div><p style="margin-top:10px"><button type="submit">Add Closer</button></p></form>
  <h3>Add Manager</h3>
  <form method="post" action="/admin/add-manager"><div class="grid">
    <div><label>Slug</label><input name="slug" required pattern="[a-z0-9][a-z0-9_-]+"></div>
    <div><label>Full Name</label><input name="name" required></div>
    <div><label>Slack User ID</label><input name="slack_user_id" placeholder="U..." required></div>
  </div><p style="margin-top:10px"><button type="submit">Add Manager</button></p></form>
  </details>
</div>"""


async def _render_approvals(deps: Deps, status_filter: str) -> str:
    async with deps.sessions() as s:
        q = select(ApprovalItem).order_by(ApprovalItem.created_at.desc()).limit(40)
        if status_filter != "all":
            q = q.where(ApprovalItem.status == status_filter)
        items = (await s.scalars(q)).all()

    filters = " ".join(
        f'<a class="pill" style="text-decoration:none;{"background:#0f172a;color:#fff" if status_filter == st else ""}" '
        f'href="/admin?tab=approvals&status={st}">{st.capitalize()}</a>'
        for st in ("pending", "approved", "rejected", "snoozed", "failed", "all")
    )
    actor = deps.ws.roster.managers[0].slug if deps.ws.roster.managers else "admin"
    cards = []
    for it in items:
        p = it.payload_json
        if it.action_type == "send_email":
            body_html = (
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/approve">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}">'
                f'<div class="muted" style="margin-bottom:6px">To: {_esc(", ".join(p.get("to", [])))}</div>'
                f'<label>Subject</label><input name="edited_subject" value="{_esc(p.get("subject", ""))}">'
                f'<label style="margin-top:8px">Body</label><textarea class="sm" name="edited_body">{_esc(p.get("body", ""))}</textarea>'
                f'<div class="row" style="margin-top:8px"><button class="primary sm" type="submit">Approve &amp; Send</button></div></form>'
            ) if it.status in ("pending", "snoozed") else f'<pre>Subject: {_esc(p.get("subject"))}\n\n{_esc(p.get("body"))}</pre>'
        elif it.action_type == "send_sms":
            body_html = (
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/approve">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}">'
                f'<label>SMS to {_esc(p.get("remote_phone"))}</label>'
                f'<textarea class="sm" name="edited_body">{_esc(p.get("text", ""))}</textarea>'
                f'<div class="row" style="margin-top:8px"><button class="primary sm" type="submit">Approve &amp; Send</button></div></form>'
            ) if it.status in ("pending", "snoozed") else f'<pre>{_esc(p.get("text"))}</pre>'
        else:
            prev = p.get("preview", {})
            body_html = (
                f'<p>Amount: <b>{_usd(p.get("amount_cents", 0))}</b> · '
                f'Payout: <b>{_usd(prev.get("payout_cents", 0))}</b> ({prev.get("rate_percent")}%)</p>'
            )
            if it.status in ("pending", "snoozed"):
                body_html += (
                    f'<form method="post" action="/admin/approvals/{_esc(it.id)}/approve" style="display:inline">'
                    f'<input type="hidden" name="actor" value="{_esc(actor)}"><button class="primary sm" type="submit">Approve Revenue</button></form>'
                )

        secondary = ""
        if it.status in ("pending", "snoozed"):
            secondary = (
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/snooze" style="display:inline">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}"><button class="secondary sm" type="submit">Snooze 4h</button></form> '
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/reject" style="display:inline">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}"><button class="danger sm" type="submit">Reject</button></form>'
            )
        cards.append(
            f'<div class="card"><div class="row" style="justify-content:space-between;margin-bottom:8px">'
            f'<div><b>{_esc(it.summary)}</b> <span class="pill">{_esc(it.status)}</span> '
            f'<span class="muted">{_esc(it.action_type)} · {_esc(it.rep_slug)}</span></div>'
            f'<div>{secondary}</div></div>{body_html}</div>'
        )

    rep_opts = "".join(f'<option value="{_esc(r.slug)}">{_esc(r.name)} ({_esc(r.slug)})</option>'
                       for r in deps.ws.roster.reps)
    return f"""
<div class="card">
  <div class="row" style="justify-content:space-between">
    <h2 style="margin:0">Approval Queue</h2><div class="row">{filters}</div>
  </div>
</div>
{"".join(cards) or '<div class="card muted">No approval items matching this filter.</div>'}
<div class="card">
  <h2>Test Live AI &amp; Slack (Sample Strategy Call)</h2>
  <p class="muted">Runs a sample Fathom transcript through your live AI model ({_esc(deps.settings.llm_model_closer)}) using the closer's <code>voice.md</code> and <code>matrix.yaml</code>. In Pilot Draft-Only mode, approving the Slack card sends nothing to Close.</p>
  <form method="post" action="/admin/test-ai" class="row">
    <select name="rep_slug" style="max-width:280px">{rep_opts}</select>
    <button class="secondary" type="submit" name="send_to_slack" value="0">Preview Only</button>
    <button class="primary" type="submit" name="send_to_slack" value="1">Run &amp; Send Approval Card to Slack</button>
  </form>
</div>"""


async def _render_playbooks(deps: Deps, file: str, load_close: bool) -> str:
    editable = _editable_files(deps)
    if file not in {p for p, _ in editable}:
        file = "playbooks/workflows.yaml"
    target = _resolve_workspace_file(deps, file)
    content = target.read_text() if target.exists() else ""

    mapper_html = ""
    if load_close and deps.settings.close_api_key:
        try:
            statuses = await deps.close.list_opportunity_statuses()
            fields = await deps.close.list_lead_custom_fields()
            acts = await deps.close.list_custom_activity_types()
            wf = deps.ws.workflows

            def sel(name: str, items: list[dict], current: str, label_key: str = "name") -> str:
                opts = [f'<option value="{_esc(current)}">{_esc(current)} (current)</option>']
                for it in items:
                    val = it["id"]
                    lbl = it.get(label_key) or it.get("label") or val
                    s_attr = " selected" if val == current else ""
                    opts.append(f'<option value="{_esc(val)}"{s_attr}>{_esc(lbl)} ({_esc(val)})</option>')
                return f'<select name="{name}">{"".join(opts)}</select>'

            mapper_html = f"""
<form method="post" action="/admin/map-close-ids" style="margin-top:12px">
  <div class="grid">
    <div><label>Opportunity: Deposit</label>{sel("deposit_status", statuses, wf.close_opportunity_statuses.get("deposit", ""), "label")}</div>
    <div><label>Opportunity: Closed Won</label>{sel("won_status", statuses, wf.close_opportunity_statuses.get("closed_won", ""), "label")}</div>
    <div><label>Lead Field: Follow-Up Bucket</label>{sel("cf_bucket", fields, wf.close_custom_fields.follow_up_bucket)}</div>
    <div><label>Lead Field: Follow-Up Date</label>{sel("cf_date", fields, wf.close_custom_fields.follow_up_date)}</div>
    <div><label>Lead Field: No-Show Count</label>{sel("cf_noshow", fields, wf.close_custom_fields.no_show_count)}</div>
    <div><label>Activity: Strategy Call</label>{sel("act_strategy", acts, wf.close_custom_activity_types.get("strategy_call", ""))}</div>
    <div><label>Activity: No-Show</label>{sel("act_noshow", acts, wf.close_custom_activity_types.get("no_show", ""))}</div>
    <div><label>Activity: Cancellation</label>{sel("act_cancel", acts, wf.close_custom_activity_types.get("cancellation", ""))}</div>
    <div><label>Activity: Deposit</label>{sel("act_deposit", acts, wf.close_custom_activity_types.get("deposit", ""))}</div>
  </div>
  <p style="margin-top:12px"><button class="primary" type="submit">Save Close Mapping to workflows.yaml</button></p>
</form>"""
        except Exception as e:
            mapper_html = f'<div class="msg err" style="margin-top:10px">Could not load Close IDs: {_esc(e)}</div>'

    links = " ".join(
        f'<a class="pill" style="text-decoration:none;margin:0 6px 6px 0;{"background:#0f172a;color:#fff" if p == file else ""}" '
        f'href="/admin?tab=playbooks&file={quote(p)}">{_esc(label)}</a>'
        for p, label in editable
    )
    return f"""
<div class="card">
  <div class="row" style="justify-content:space-between">
    <div><h2 style="margin:0">Close Field &amp; Status Mapper</h2>
      <p class="muted" style="margin:4px 0 0">Pick your Close statuses, custom fields, and custom activities from live dropdowns.</p></div>
    <a class="btn secondary" href="/admin?tab=playbooks&load_close=1">Load Close Dropdowns</a>
  </div>
  {mapper_html}
</div>
<div class="card">
  <div style="margin-bottom:12px">{links}</div>
  <h2>Editing <code>{_esc(file)}</code></h2>
  <form method="post" action="/admin/save-file">
    <input type="hidden" name="file" value="{_esc(file)}">
    <textarea name="content">{_esc(content)}</textarea>
    <p style="margin-top:10px"><button class="primary" type="submit">Validate &amp; Save</button></p>
  </form>
</div>"""


def build_admin_router(get_deps: Callable[[], Deps], reload_runtime: Callable[[], None] | None = None) -> APIRouter:
    router = APIRouter(prefix="/admin")
    do_reload = reload_runtime or (lambda: None)

    @router.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, err: str = "") -> HTMLResponse:
        banner = f'<div class="msg err">{_esc(err)}</div>' if err else ""
        doc = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign In - Closer Co-Pilot</title><style>{CSS}</style></head><body>
<div class="card" style="max-width:400px;margin:70px auto">
  <h2>Closer Co-Pilot Sign In</h2>
  <p class="muted">Enter your admin password to continue.</p>
  {banner}
  <form method="post" action="/admin/login">
    <label>Admin Password</label>
    <input name="password" type="password" required autofocus autocomplete="current-password">
    <p style="margin-top:12px"><button class="primary" type="submit" style="width:100%">Sign In</button></p>
  </form>
</div></body></html>"""
        return HTMLResponse(doc)

    @router.post("/login")
    async def login_submit(request: Request) -> RedirectResponse:
        deps = get_deps()
        if not deps.settings.admin_password:
            raise HTTPException(503, "Admin UI disabled: set ADMIN_PASSWORD in .env")
        _check_same_origin(request)
        _check_rate_limit(request)
        f = await _form(request)
        if not secrets.compare_digest(f.get("password", ""), deps.settings.admin_password):
            _record_auth_failure(request)
            return RedirectResponse("/admin/login?err=Incorrect+password", status_code=303)
        resp = RedirectResponse("/admin", status_code=303)
        is_https = _base_url(request).startswith("https://")
        resp.set_cookie(
            SESSION_COOKIE, _make_session_token(deps.settings.admin_password),
            max_age=SESSION_TTL_SECONDS, httponly=True, secure=is_https, samesite="lax", path="/",
        )
        return resp

    @router.post("/logout")
    async def logout_submit(request: Request) -> RedirectResponse:
        _check_same_origin(request)
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    @router.get("", response_model=None)
    async def admin_home(
        request: Request, tab: str = "", file: str = "playbooks/workflows.yaml",
        status: str = "pending", date: str = "", discover: int = 0, load_close: int = 0,
        msg: str = "", err: str = "",
    ) -> Response:
        deps = get_deps()
        if (deps.settings.admin_password and not _is_authenticated(request, deps.settings.admin_password)
                and not request.headers.get("authorization")
                and "text/html" in request.headers.get("accept", "")):
            return RedirectResponse("/admin/login", status_code=303)
        check_admin_auth(request, deps.settings.admin_password)
        if not tab:
            tab = "reports" if _setup_ready(deps) else "setup"
        if tab == "reports":
            body = await _render_reports(deps, date or None)
        elif tab == "setup":
            body = await _render_setup(deps, request)
        elif tab == "team":
            body = await _render_team(deps, bool(discover))
        elif tab == "approvals":
            body = await _render_approvals(deps, status)
        else:
            tab = "playbooks"
            body = await _render_playbooks(deps, file, bool(load_close))
        return _page(deps, tab, body, msg, err)

    # --- Setup handlers ------------------------------------------------------

    @router.post("/setup/slack")
    async def setup_slack(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        updates: dict[str, str] = {}
        for k in ("slack_bot_token", "slack_signing_secret"):
            if f.get(k, "").strip():
                updates[k.upper()] = f[k].strip()
        for k in ("slack_ceo_channel_id", "slack_pm_channel_id"):
            if k in f:
                updates[k.upper()] = f[k].strip()
        if updates:
            update_env(updates)
            do_reload()
        try:
            res = await get_deps().slack.auth_test()
            team = res.get("team", "Slack")
            return RedirectResponse(f"/admin?tab=setup&msg={quote(f'Slack connected to {team}!')}", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=setup&err={quote(f'Slack saved, auth test failed: {e}')}", status_code=303)

    @router.post("/setup/close")
    async def setup_close(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        updates: dict[str, str] = {}
        for k in ("close_api_key", "close_webhook_secret"):
            if f.get(k, "").strip():
                updates[k.upper()] = f[k].strip()
        if f.get("close_org_id", "").strip():
            updates["CLOSE_ORG_ID"] = f["close_org_id"].strip()
        if updates:
            update_env(updates)
            do_reload()
        try:
            me = await get_deps().close.get_me()
            orgs = me.get("organizations") or []
            if orgs and not get_deps().settings.close_org_id:
                update_env({"CLOSE_ORG_ID": orgs[0]["id"]})
                do_reload()
            org_name = orgs[0].get("name", "Close") if orgs else "Close"
            return RedirectResponse(f"/admin?tab=setup&msg={quote(f'Close connected to {org_name}!')}", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=setup&err={quote(f'Close test failed: {e}')}", status_code=303)

    @router.post("/setup/close-webhook")
    async def setup_close_webhook(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        if not deps.settings.close_api_key:
            return RedirectResponse("/admin?tab=setup&err=Save+a+Close+API+key+first", status_code=303)
        url = f"{_base_url(request)}/webhooks/close"
        events = [
            {"object_type": "activity.meeting", "action": "created"},
            {"object_type": "activity.email", "action": "created"},
            {"object_type": "activity.sms", "action": "created"},
            {"object_type": "opportunity", "action": "updated"},
        ]
        try:
            resp = await deps.close.create_webhook(url, events)
            if sig := resp.get("signature_key"):
                update_env({"CLOSE_WEBHOOK_SECRET": sig})
                do_reload()
            return RedirectResponse("/admin?tab=setup&msg=Close+webhook+registered+and+secret+saved!", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=setup&err={quote(f'Webhook setup failed: {e}')}", status_code=303)

    @router.post("/setup/close-fields")
    async def setup_close_fields(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        if not deps.settings.close_api_key:
            return RedirectResponse("/admin?tab=setup&err=Save+a+Close+API+key+first", status_code=303)
        wanted = [
            ("follow_up_bucket", "Follow-Up Bucket", "text"),
            ("follow_up_date", "Follow-Up Date", "date"),
            ("no_show_count", "No-Show Count", "number"),
        ]
        try:
            existing = {f["name"].lower(): f["id"] for f in await deps.close.list_lead_custom_fields()}
            wf_path = _resolve_workspace_file(deps, "playbooks/workflows.yaml")
            data = yaml.safe_load(wf_path.read_text())
            for key, name, ftype in wanted:
                fid = existing.get(name.lower())
                if not fid:
                    fid = (await deps.close.create_lead_custom_field(name, ftype))["id"]
                data["close_custom_fields"][key] = fid
            Workflows.model_validate(data)
            wf_path.write_text(yaml.safe_dump(data, sort_keys=False))
            deps.ws.reload()
            return RedirectResponse("/admin?tab=setup&msg=Close+custom+fields+ready+and+mapped+in+workflows.yaml!", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=setup&err={quote(f'Field creation failed: {e}')}", status_code=303)

    @router.post("/setup/fathom")
    async def setup_fathom(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        updates: dict[str, str] = {}
        for k in ("fathom_api_key", "fathom_webhook_secret"):
            if f.get(k, "").strip():
                updates[k.upper()] = f[k].strip()
        if updates:
            update_env(updates)
            do_reload()
        try:
            await get_deps().fathom.list_meetings(utcnow(), [])
            return RedirectResponse("/admin?tab=setup&msg=Fathom+API+connected!", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=setup&err={quote(f'Fathom test failed: {e}')}", status_code=303)

    @router.post("/setup/safety")
    async def setup_safety(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        update_env({
            "PILOT_DRAFT_ONLY": "true" if f.get("pilot_draft_only") == "true" else "false",
            "LLM_MODEL_CLOSER": f.get("llm_model_closer", "").strip() or deps.settings.llm_model_closer,
            "LLM_MODEL_PM": f.get("llm_model_pm", "").strip() or deps.settings.llm_model_pm,
        })
        do_reload()
        return RedirectResponse("/admin?tab=setup&msg=Safety+and+AI+settings+updated!", status_code=303)

    # --- Team handlers -------------------------------------------------------

    @router.post("/add-closer")
    async def add_closer(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        slug = f.get("slug", "").strip()
        if not SLUG_RE.match(slug):
            return RedirectResponse("/admin?tab=team&err=Invalid+slug", status_code=303)
        roster_path = _resolve_workspace_file(deps, "reps/roster.yaml")
        data = yaml.safe_load(roster_path.read_text())
        if any(r["slug"] == slug for r in data.get("reps", [])):
            return RedirectResponse(f"/admin?tab=team&err=Closer+{quote(slug)}+already+exists", status_code=303)
        voice_rel = f"reps/{slug}/voice.md"
        rep = Rep(
            slug=slug, name=f["name"].strip(), email=f["email"].strip(),
            close_user_id=f["close_user_id"].strip(), slack_user_id=f["slack_user_id"].strip(),
            timezone=f.get("timezone", "America/New_York").strip(),
            eod_hour_local=int(f.get("eod_hour_local", "17")),
            voice_file=voice_rel, pilot_draft_only=f.get("pilot_draft_only") == "true", active=True,
        )
        data.setdefault("reps", []).append(rep.model_dump())
        Roster.model_validate(data)
        roster_path.write_text(yaml.safe_dump(data, sort_keys=False))
        voice_path = deps.ws.root / voice_rel
        voice_path.parent.mkdir(parents=True, exist_ok=True)
        if not voice_path.exists():
            tmpl = (deps.ws.root / "reps/_template/voice.md").read_text()
            first = rep.name.split()[0]
            voice_path.write_text(tmpl.replace("{{Rep Name}}", rep.name).replace("{{First Name}}", first))
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=team&msg=Added+{quote(rep.name)}", status_code=303)

    @router.post("/add-manager")
    async def add_manager(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        slug = f.get("slug", "").strip()
        if not SLUG_RE.match(slug):
            return RedirectResponse("/admin?tab=team&err=Invalid+slug", status_code=303)
        roster_path = _resolve_workspace_file(deps, "reps/roster.yaml")
        data = yaml.safe_load(roster_path.read_text())
        if any(m["slug"] == slug for m in data.get("managers", [])):
            return RedirectResponse(f"/admin?tab=team&err=Manager+{quote(slug)}+already+exists", status_code=303)
        mgr = Manager(slug=slug, name=f["name"].strip(), slack_user_id=f["slack_user_id"].strip())
        data.setdefault("managers", []).append(mgr.model_dump())
        Roster.model_validate(data)
        roster_path.write_text(yaml.safe_dump(data, sort_keys=False))
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=team&msg=Added+manager+{quote(mgr.name)}", status_code=303)

    @router.post("/toggle-closer")
    async def toggle_closer(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        slug, field = f.get("slug", ""), f.get("field", "")
        if field not in ("pilot_draft_only", "active"):
            raise HTTPException(400, "Invalid field")
        roster_path = _resolve_workspace_file(deps, "reps/roster.yaml")
        data = yaml.safe_load(roster_path.read_text())
        for r in data.get("reps", []):
            if r["slug"] == slug:
                r[field] = not bool(r.get(field, False))
        Roster.model_validate(data)
        roster_path.write_text(yaml.safe_dump(data, sort_keys=False))
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=team&msg=Updated+{quote(slug)}", status_code=303)

    @router.post("/remove-closer")
    async def remove_closer(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        slug = (await _form(request)).get("slug", "")
        roster_path = _resolve_workspace_file(deps, "reps/roster.yaml")
        data = yaml.safe_load(roster_path.read_text())
        data["reps"] = [r for r in data.get("reps", []) if r["slug"] != slug]
        Roster.model_validate(data)
        roster_path.write_text(yaml.safe_dump(data, sort_keys=False))
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=team&msg=Removed+closer+{quote(slug)}", status_code=303)

    @router.post("/remove-manager")
    async def remove_manager(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        slug = (await _form(request)).get("slug", "")
        roster_path = _resolve_workspace_file(deps, "reps/roster.yaml")
        data = yaml.safe_load(roster_path.read_text())
        data["managers"] = [m for m in data.get("managers", []) if m["slug"] != slug]
        Roster.model_validate(data)
        roster_path.write_text(yaml.safe_dump(data, sort_keys=False))
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=team&msg=Removed+manager+{quote(slug)}", status_code=303)

    # --- Reports, Playbooks, Approvals, AI Test handlers ---------------------

    @router.post("/generate-brief")
    async def generate_brief(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        today = utcnow().date().isoformat()
        try:
            for rep in deps.ws.roster.reps:
                if not rep.active:
                    continue
                m = (await reporting.rep_eod_metrics(deps, rep.slug, today)).model_dump()
                await reporting._upsert_report(deps, today, rep.slug, "rep_eod", metrics_json=m)
            inputs = await reporting.ceo_brief_inputs(deps, today, utcnow())
            from sales_ai.agents import pm_agent
            brief_md = await pm_agent.ceo_brief(deps, inputs.model_dump())
            await reporting._upsert_report(deps, today, None, "ceo_brief", status="generated",
                                           metrics_json=inputs.model_dump(), notes_text=brief_md)
            return RedirectResponse(f"/admin?tab=reports&date={today}&msg=CEO+brief+generated!", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/admin?tab=reports&err={quote(f'Brief generation failed: {e}')}", status_code=303)

    @router.post("/map-close-ids")
    async def map_close_ids(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        wf_path = _resolve_workspace_file(deps, "playbooks/workflows.yaml")
        data = yaml.safe_load(wf_path.read_text())
        if f.get("deposit_status", "").strip():
            data["close_opportunity_statuses"]["deposit"] = f["deposit_status"].strip()
        if f.get("won_status", "").strip():
            data["close_opportunity_statuses"]["closed_won"] = f["won_status"].strip()
        data["close_custom_fields"]["follow_up_bucket"] = f["cf_bucket"].strip()
        data["close_custom_fields"]["follow_up_date"] = f["cf_date"].strip()
        data["close_custom_fields"]["no_show_count"] = f["cf_noshow"].strip()
        data["close_custom_activity_types"]["strategy_call"] = f["act_strategy"].strip()
        data["close_custom_activity_types"]["no_show"] = f["act_noshow"].strip()
        data["close_custom_activity_types"]["cancellation"] = f["act_cancel"].strip()
        data["close_custom_activity_types"]["deposit"] = f["act_deposit"].strip()
        Workflows.model_validate(data)
        wf_path.write_text(yaml.safe_dump(data, sort_keys=False))
        deps.ws.reload()
        return RedirectResponse("/admin?tab=playbooks&msg=Close+mapping+saved!", status_code=303)

    @router.post("/save-file")
    async def save_file(request: Request) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        rel, content = f.get("file", ""), f.get("content", "")
        target = _resolve_workspace_file(deps, rel)
        try:
            if rel in VALIDATORS:
                VALIDATORS[rel].model_validate(yaml.safe_load(content))
        except Exception as e:
            return RedirectResponse(
                f"/admin?tab=playbooks&file={quote(rel)}&err={quote(f'Validation failed: {e}')}",
                status_code=303,
            )
        target.write_text(content)
        deps.ws.reload()
        return RedirectResponse(f"/admin?tab=playbooks&file={quote(rel)}&msg=Saved+{quote(rel)}", status_code=303)

    @router.post("/approvals/{item_id}/{decision}")
    async def decide_approval(request: Request, item_id: str, decision: str) -> RedirectResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        actor = f.get("actor") or "admin"
        try:
            await queue.decide(
                deps, item_id, decision, actor,
                edited_subject=f.get("edited_subject"), edited_body=f.get("edited_body"),
            )
        except Exception as e:
            return RedirectResponse(f"/admin?tab=approvals&err={quote(str(e))}", status_code=303)
        return RedirectResponse(f"/admin?tab=approvals&msg=Updated+{quote(item_id)}", status_code=303)

    @router.post("/test-ai", response_class=HTMLResponse)
    async def test_ai(request: Request) -> HTMLResponse:
        deps = get_deps()
        check_admin_auth(request, deps.settings.admin_password)
        f = await _form(request)
        if not deps.ws.roster.reps:
            return _page(deps, "approvals", '<div class="card"><a href="/admin?tab=team">Add a closer first</a></div>',
                         err="Add at least one closer in Team before running the AI test.")
        rep = deps.ws.roster.rep(f.get("rep_slug") or deps.ws.roster.reps[0].slug)
        meeting = FathomMeeting(
            recording_id=f"test-{int(utcnow().timestamp())}",
            url="https://fathom.video/calls/test",
            title="Strategy Call - Sam (Test)",
            recorded_by={"name": rep.name, "email": rep.email},
            transcript=SAMPLE_TRANSCRIPT,
        )
        try:
            card = await compact(deps, meeting)
            from sales_ai.agents.rep_agent import PURPOSES, SHAPES, SYSTEM
            from sales_ai.workflows.resource_matcher import pick_resources

            resources = await pick_resources(deps, "lead_test", [card.model_dump()], card.call_type)
            system = SYSTEM.format(
                channel="email", voice=deps.ws.text(rep.voice_file),
                writing=deps.ws.text("skills/message_writing.md"),
                picking=deps.ws.text("skills/resource_picking.md"), shape=SHAPES["email"],
            )
            user = json.dumps({
                "task": PURPOSES["post_call_recap"], "closer_name": rep.name,
                "lead": {"display_name": "Sam (Test Lead)", "contacts": [{"emails": [{"email": "sam@example.com"}]}]},
                "recent_activity": [], "call_cards": [card.model_dump()], "next_call_booked": False,
                "follow_up_bucket": None, "candidate_resources": [r.model_dump() for r in resources],
            })
            draft = await deps.llm.complete_json(deps.settings.llm_model_closer, system, user)
        except Exception as e:
            return _page(deps, "approvals", '<div class="card"><a href="/admin?tab=approvals">Back</a></div>',
                         err=f"LLM call failed: {type(e).__name__}: {e}")
        slack_note = ""
        if f.get("send_to_slack") == "1":
            if not deps.settings.slack_bot_token.removeprefix("xoxb-"):
                slack_note = '<div class="msg err">Slack is not connected yet. Connect Slack in Setup first.</div>'
            else:
                try:
                    item = await queue.enqueue(
                        deps,
                        idempotency_key=f"sample_call:{rep.slug}:{int(utcnow().timestamp())}",
                        action_type="send_email",
                        rep_slug=rep.slug,
                        lead_id="lead_test",
                        summary=f"Sample Call Recap for Sam (Test) - {rep.name}",
                        payload={
                            "to": ["sam@example.com"],
                            "subject": draft.get("subject", "Following up on our call"),
                            "body": draft.get("body", ""),
                            "resource_id": draft.get("resource_id"),
                            "sender": rep.email,
                        },
                    )
                    slack_note = (
                        f'<div class="msg ok">Sent approval card to Slack DM for {_esc(rep.name)} '
                        f'(<code>{_esc(rep.slack_user_id)}</code>, item <code>{_esc(item.id)}</code>). '
                        f'Click Approve, Edit, Reject, Snooze, or Flag in Slack to test!</div>'
                    )
                except Exception as e:
                    slack_note = f'<div class="msg err">Draft generated, but Slack DM failed: {_esc(e)}</div>'
        body = f"""{slack_note}
<div class="card"><h2>1. Compacted Call Card</h2>
<pre>{_esc(card.model_dump_json(indent=2))}</pre></div>
<div class="card"><h2>2. Drafted Follow-Up Email ({_esc(rep.name)})</h2>
<p><b>Subject:</b> {_esc(draft.get("subject"))}</p>
<p><b>Resource picked:</b> <code>{_esc(draft.get("resource_id"))}</code></p>
<pre>{_esc(draft.get("body"))}</pre>
<p><a class="btn secondary" href="/admin?tab=approvals">Back to Approvals</a></p></div>"""
        return _page(deps, "approvals", body, msg=f"Live LLM test succeeded with {deps.settings.llm_model_closer}")

    return router
