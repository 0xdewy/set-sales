"""Password-protected Admin & Executive Dashboard (`/admin`).

Provides:
- Overview / Reports (CEO daily briefs, closer EOD scorecards, commission ledger, pipeline buckets)
- Guided Connections (1-click Slack App Manifest, Close auto-discovery, Fathom webhook copy, AI presets)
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
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from set_sails.admin_assets import APP_JS, CSS, ICONS
from set_sails.approvals import queue
from set_sails.compaction.pipeline import compact
from set_sails.config import Commissions, Manager, Matrix, Rep, Roster, Workflows
from set_sails.db.models import ApprovalItem, CommissionPayout, EodReport, ScheduledJob, utcnow
from set_sails.deps import Deps
from set_sails.env_store import mask_secret, update_env
from set_sails.schemas.webhooks import FathomMeeting
from set_sails.workflows import reporting

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
STATIC_FILES = [
    ("playbooks/workflows.yaml", "Workflows & Close IDs", Workflows),
    ("playbooks/commissions.yaml", "Commission Rules", Commissions),
    ("playbooks/products.md", "Product Knowledge (Packages)", None),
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
     "text": "I am a Data Analyst at $85k and keep getting ghosted on Data Engineer roles."},
    {"timestamp": "00:01:10", "speaker": {"display_name": "Closer"},
     "text": "Got it. Our Gold DE + AI bundle is $30,000 ($22,500 without AI), with 1:1 SMEs, Job Apply, and our 20-interview guarantee."},
    {"timestamp": "00:01:30", "speaker": {"display_name": "Sam"},
     "text": "Price feels steep right now, I need to see the ROI math before committing."},
    {"timestamp": "00:01:55", "speaker": {"display_name": "Closer"},
     "text": "Totally fair. Let me send you our 3-minute ROI breakdown and we can reconnect Thursday."},
]

AI_PRESETS = [
    ("DeepSeek", "openai", "https://api.deepseek.com", "deepseek-chat", "deepseek-chat",
     "https://platform.deepseek.com/api_keys"),
    ("OpenAI", "openai", "", "gpt-4.1-mini", "gpt-4.1",
     "https://platform.openai.com/api-keys"),
    ("Anthropic", "anthropic", "", "claude-sonnet-4-20250514", "claude-sonnet-4-20250514",
     "https://console.anthropic.com/settings/keys"),
    ("OpenRouter", "openai", "https://openrouter.ai/api/v1", "openai/gpt-4.1-mini", "openai/gpt-4.1",
     "https://openrouter.ai/keys"),
]


def _esc(s: object) -> str:
    return html.escape("" if s is None else str(s))


def _usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def _initials(name: str) -> str:
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()


def _base_url(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or "sales.dewy.ch"
    ).split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/")


def _safe_next(raw: str) -> str:
    if raw and raw.startswith("/admin") and not raw.startswith("//"):
        return raw
    return "/admin"


def _secret_input(name: str, label: str, current: str, placeholder: str) -> str:
    configured = bool(current)
    masked = mask_secret(current)
    hint_cls = "hint ok" if configured else "hint"
    return (
        f'<div class="field">'
        f'<label>{label}<span class="{hint_cls}">{_esc(masked)}</span></label>'
        f'<div class="input-wrap">'
        f'<input name="{name}" type="password" placeholder="{_esc(placeholder)}" autocomplete="off">'
        f'<button type="button" class="eye-btn" data-toggle-pw>Show</button>'
        f"</div></div>"
    )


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


SESSION_COOKIE = "set_sails_session"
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
    if len(_AUTH_FAILURES) > 1000:
        for k in list(_AUTH_FAILURES.keys()):
            if not any(now - t < AUTH_WINDOW_SECONDS for t in _AUTH_FAILURES[k]):
                _AUTH_FAILURES.pop(k, None)
    recent = [t for t in _AUTH_FAILURES.get(ip, []) if now - t < AUTH_WINDOW_SECONDS]
    if recent:
        _AUTH_FAILURES[ip] = recent
    else:
        _AUTH_FAILURES.pop(ip, None)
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


def _same_origin_url(candidate: str, base: str) -> bool:
    cand = candidate.rstrip("/")
    if cand == base:
        return True
    # Allow TLS-terminating reverse proxies where upstream omits X-Forwarded-Proto
    cp, bp = urlparse(cand), urlparse(base)
    return cp.scheme == "https" and bool(cp.netloc) and cp.netloc == bp.netloc


def _check_same_origin(request: Request) -> None:
    sfs = request.headers.get("sec-fetch-site", "").lower()
    if sfs and sfs not in ("same-origin", "none"):
        raise HTTPException(403, "Cross-site request blocked")
    base = _base_url(request)
    origin = request.headers.get("origin", "").rstrip("/")
    if origin and not _same_origin_url(origin, base):
        raise HTTPException(403, "Origin mismatch")
    if not origin:
        referer = request.headers.get("referer", "")
        if referer:
            rp = urlparse(referer)
            ref_origin = f"{rp.scheme}://{rp.netloc}" if rp.scheme and rp.netloc else ""
            if not ref_origin or not _same_origin_url(ref_origin, base):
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
    raise HTTPException(401, "Admin auth required", headers={"WWW-Authenticate": 'Basic realm="Set Sails Admin"'})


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


def _page(deps: Deps, tab: str, body: str, msg: str = "", err: str = "", pending_count: int = 0) -> HTMLResponse:
    s = deps.settings
    pilot = (
        '<span class="pill warn"><span class="dot warn"></span>Draft-Only Pilot</span>'
        if s.pilot_draft_only
        else '<span class="pill ok"><span class="dot ok"></span>Live Sends On</span>'
    )
    tabs = [
        ("reports", "Overview"),
        ("setup", "Connections"),
        ("team", "Team"),
        ("approvals", "Approvals"),
        ("playbooks", "Playbooks"),
    ]
    nav_parts = []
    for k, label in tabs:
        badge = f'<span class="badge">{pending_count}</span>' if k == "approvals" and pending_count > 0 else ""
        cls = "active" if tab == k else ""
        nav_parts.append(f'<a href="/admin?tab={k}" class="{cls}">{ICONS[k]}{label}{badge}</a>')
    nav = "".join(nav_parts)
    banner = ""
    if msg:
        banner += f'<div class="msg ok">{ICONS["check"]}<span>{_esc(msg)}</span></div>'
    if err:
        banner += f'<div class="msg err"><span>{_esc(err)}</span></div>'
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Closer Co-Pilot</title><style>{CSS}</style>
<script src="/admin/app.js" defer></script></head><body>
<div class="shell">
<header class="topbar">
  <a class="brand" href="/admin">
    <span class="brand-mark">{ICONS["logo"]}</span>
    <h1>Closer Co-Pilot</h1>
    {pilot}
  </a>
  <nav>{nav}<form method="post" action="/admin/logout" style="display:inline;margin-left:6px"><button class="secondary sm" type="submit">Sign Out</button></form></nav>
</header>
{banner}{body}
</div></body></html>"""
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
        f'<a class="pill {"active" if b.report_date == report_date else ""}" '
        f'href="/admin?tab=reports&date={quote(b.report_date)}">{_esc(b.report_date)}</a>'
        for b in briefs
    )
    brief_html = (
        f'<pre>{_esc(active_brief.notes_text or "Empty brief")}</pre>'
        if active_brief else
        '<div class="empty">No CEO brief for this date yet. Click <b>Generate Brief Now</b> to build one from live data.</div>'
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
        f'<span class="pill">{_esc(k.replace("_", " ").title())}: <b>{len(v)}</b></span>'
        for k, v in sorted(buckets.items())
    ) or '<span class="muted">No active follow-up cadences yet.</span>'

    return f"""
<div class="kpis">
  <div class="kpi ok"><div class="label">Closed Won</div><div class="val">{_usd(won_cents)}</div></div>
  <div class="kpi"><div class="label">Deposits</div><div class="val">{_usd(deposits_cents)}</div></div>
  <div class="kpi"><div class="label">Clawbacks</div><div class="val">{_usd(clawback_cents)}</div></div>
  <div class="kpi"><div class="label">Net Commissions</div><div class="val">{_usd(net_payouts)}</div></div>
  <div class="kpi accent"><div class="label">Pending Approvals</div><div class="val">{pending_count}</div></div>
</div>
<div class="card">
  <div class="card-head">
    <div><h2>CEO Daily Brief ({_esc(report_date)})</h2><div class="row" style="margin-top:8px">{date_links}</div></div>
    <form method="post" action="/admin/generate-brief"><button class="primary" type="submit" data-busy="Generating...">Generate Brief Now</button></form>
  </div>
  {brief_html}
</div>
<div class="card">
  <div class="card-head"><h2>Follow-Up Pipeline Buckets</h2></div>
  <div class="row">{bucket_pills}</div>
</div>
<div class="card">
  <div class="card-head"><h2>Closer EOD Scorecards ({_esc(report_date)})</h2></div>
  <table><thead><tr>
    <th>Closer</th><th>Booked</th><th>Completed</th><th>Canceled</th><th>Call Cards</th><th>Sent</th><th>Pending</th><th>Rep Note</th>
  </tr></thead><tbody>{eod_rows or '<tr><td colspan="8" class="empty">No EOD scorecards recorded for this date yet.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <div class="card-head"><h2>Commission Ledger</h2></div>
  <table><thead><tr>
    <th>Date</th><th>Closer</th><th>Lead</th><th>Event</th><th>Deal</th><th>Rate</th><th>Payout</th><th>Status</th>
  </tr></thead><tbody>{payout_rows or '<tr><td colspan="8" class="empty">No commission payouts recorded yet.</td></tr>'}</tbody></table>
</div>"""


async def _render_setup(deps: Deps, request: Request) -> str:
    s = deps.settings
    base = _base_url(request)
    manifest = slack_manifest_yaml(base)
    manifest_url = f"https://api.slack.com/apps?new_app=1&manifest_yaml={quote(manifest)}"

    slack_ok = bool(s.slack_bot_token.removeprefix("xoxb-") and s.slack_signing_secret)
    close_ok = bool(s.close_api_key)
    fathom_ok = bool(s.fathom_api_key)
    llm_ok = bool(s.active_llm_key)
    done_count = sum([slack_ok, close_ok, fathom_ok, llm_ok])
    pct = int(done_count * 100 / 4)

    def badge(ok: bool, label_ok: str = "Connected", label_no: str = "Needs setup") -> str:
        if ok:
            return f'<span class="pill ok">{ICONS["check"]}{label_ok}</span>'
        return f'<span class="pill warn">{label_no}</span>'

    def step_badge(num: int, ok: bool) -> str:
        if ok:
            return f'<span class="step-num done">{ICONS["check"]}</span>'
        return f'<span class="step-num">{num}</span>'

    channels: list[tuple[str, str]] = []
    if slack_ok:
        try:
            cursor = None
            raw_channels: list[dict] = []
            for _ in range(10):
                kw: dict[str, Any] = {"types": "public_channel,private_channel", "limit": 200}
                if cursor:
                    kw["cursor"] = cursor
                resp = await deps.slack.conversations_list(**kw)
                raw_channels.extend(resp.get("channels", []))
                cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
            channels = sorted((c["id"], f'#{c["name"]}') for c in raw_channels)
        except Exception:
            channels = []

    def ch_select(name: str, label: str, current: str) -> str:
        if not channels:
            return (
                f'<div class="field"><label>{label}</label>'
                f'<input name="{name}" value="{_esc(current)}" placeholder="Connect Slack first to pick from a dropdown"></div>'
            )
        opts = ['<option value="">-- Select a Slack channel --</option>']
        for cid, ch_label in channels:
            sel = " selected" if cid == current else ""
            opts.append(f'<option value="{_esc(cid)}"{sel}>{_esc(ch_label)}</option>')
        return f'<div class="field"><label>{label}</label><select name="{name}">{"".join(opts)}</select></div>'

    preset_btns = "".join(
        f'<button type="button" class="secondary sm" data-ai-preset '
        f'data-provider="{prov}" data-base-url="{url}" data-closer="{mc}" data-pm="{mp}">{name}</button>'
        for name, prov, url, mc, mp, _ in AI_PRESETS
    )
    preset_links = "".join(
        f'<li><b>{name}:</b> <a href="{key_url}" target="_blank" rel="noopener">Open {name} API Keys {ICONS["ext"]}</a></li>'
        for name, _, _, _, _, key_url in AI_PRESETS
    )
    fathom_hook_url = f"{base}/webhooks/fathom"
    close_hook_url = f"{base}/webhooks/close"

    return f"""
<div class="card hero">
  <div class="card-head">
    <div>
      <h2>Connect Your Tools</h2>
      <p class="sub">Follow the 4 quick steps below. Every link opens the exact settings page where you copy your key.</p>
    </div>
    <span class="pill {"ok" if done_count == 4 else "warn"}">{done_count} of 4 connected</span>
  </div>
  <div class="progress-track"><div class="progress-fill" style="width:{pct}%"></div></div>
  <div class="step-chips">
    <a class="step-chip {"done" if slack_ok else ""}" href="#step-slack">{ICONS["check"] if slack_ok else "1."} Slack</a>
    <a class="step-chip {"done" if close_ok else ""}" href="#step-close">{ICONS["check"] if close_ok else "2."} Close CRM</a>
    <a class="step-chip {"done" if fathom_ok else ""}" href="#step-fathom">{ICONS["check"] if fathom_ok else "3."} Fathom</a>
    <a class="step-chip {"done" if llm_ok else ""}" href="#step-ai">{ICONS["check"] if llm_ok else "4."} AI Model</a>
  </div>
</div>

<div class="card" id="step-slack">
  <div class="card-head">
    <div>
      <h2>{step_badge(1, slack_ok)} Connect Slack</h2>
      <p class="sub">Sends post-call follow-up drafts to your closers and daily briefs to leadership.</p>
    </div>
    {badge(slack_ok)}
  </div>
  <div class="row" style="margin-bottom:10px">
    <a class="btn primary" href="{manifest_url}" target="_blank" rel="noopener">1-Click Create Slack App {ICONS["ext"]}</a>
    <a class="btn secondary" href="https://api.slack.com/apps" target="_blank" rel="noopener">Open Existing Slack Apps {ICONS["ext"]}</a>
  </div>
  <details class="guide">
    <summary>{ICONS["help"]} Where do I find my Slack keys?</summary>
    <ol>
      <li>Click <b>1-Click Create Slack App</b> above, choose your workspace, and click <b>Create</b>.</li>
      <li>Click <b>Install to Workspace</b> and approve permissions.</li>
      <li>Open <b>OAuth &amp; Permissions</b> in the left sidebar and copy <b>Bot User OAuth Token</b> (starts with <code>xoxb-</code>).</li>
      <li>Open <b>Basic Information</b> &rarr; <b>App Credentials</b> &rarr; click <b>Show</b> next to <b>Signing Secret</b> and copy it.</li>
      <li>Paste both below and click <b>Save &amp; Test Slack</b>. Then pick your CEO and Manager channels from the dropdowns.</li>
    </ol>
  </details>
  <form method="post" action="/admin/setup/slack">
    <div class="grid">
      {_secret_input("slack_bot_token", "Bot User OAuth Token", s.slack_bot_token, "xoxb-... (leave blank to keep current)")}
      {_secret_input("slack_signing_secret", "Signing Secret", s.slack_signing_secret, "Paste signing secret (leave blank to keep current)")}
      {ch_select("slack_ceo_channel_id", "CEO Daily Brief Channel", s.slack_ceo_channel_id)}
      {ch_select("slack_pm_channel_id", "Manager Approvals Channel", s.slack_pm_channel_id)}
    </div>
    <div class="action-bar">
      <button class="primary" type="submit" data-busy="Testing Slack...">Save &amp; Test Slack</button>
    </div>
  </form>
  <details class="guide" style="margin-top:12px;margin-bottom:0">
    <summary>Advanced: View Slack App Manifest YAML</summary>
    <div style="margin-top:8px">
      <button type="button" class="secondary xs" data-copy="{_esc(manifest)}">{ICONS["copy"]} Copy Manifest</button>
      <pre>{_esc(manifest)}</pre>
    </div>
  </details>
</div>

<div class="card" id="step-close">
  <div class="card-head">
    <div>
      <h2>{step_badge(2, close_ok)} Connect Close CRM</h2>
      <p class="sub">Reads leads and meetings, and sends approved follow-up emails and texts.</p>
    </div>
    {badge(close_ok)}
  </div>
  <div class="row" style="margin-bottom:10px">
    <a class="btn soft" href="https://app.close.com/settings/api/" target="_blank" rel="noopener">Open Close API Keys {ICONS["ext"]}</a>
  </div>
  <details class="guide">
    <summary>{ICONS["help"]} Where do I find my Close API key?</summary>
    <ol>
      <li>Click <b>Open Close API Keys</b> above (or open Close &rarr; <b>Settings &rarr; Developer &rarr; API Keys</b>).</li>
      <li>Click <b>+ New API Key</b>, name it <code>Closer Co-Pilot</code>, and copy the key (starts with <code>api_</code>).</li>
      <li>Paste it below and click <b>Save &amp; Test Close</b> — your Org ID fills in automatically.</li>
      <li>Click the two 1-click buttons at the bottom to register webhooks and create follow-up fields in Close.</li>
    </ol>
  </details>
  <form method="post" action="/admin/setup/close">
    <div class="grid">
      {_secret_input("close_api_key", "Close API Key", s.close_api_key, "api_... (leave blank to keep current)")}
      <div class="field">
        <label>Close Org ID <span class="hint">Auto-detected</span></label>
        <input name="close_org_id" value="{_esc(s.close_org_id)}" placeholder="orga_... (fills automatically)">
      </div>
      {_secret_input("close_webhook_secret", "Webhook Secret", s.close_webhook_secret, "Auto-filled by 1-click button below")}
    </div>
    <div class="action-bar">
      <button class="primary" type="submit" data-busy="Testing Close...">Save &amp; Test Close</button>
    </div>
  </form>
  <div class="action-bar">
    <form method="post" action="/admin/setup/close-webhook">
      <button class="secondary" type="submit" data-busy="Registering...">{"Re-register" if s.close_webhook_secret else "1-Click Register"} Close Webhook</button>
    </form>
    {badge(bool(s.close_webhook_secret), "Webhook Active", "Webhook Not Set")}
    <form method="post" action="/admin/setup/close-fields">
      <button class="secondary" type="submit" data-busy="Creating fields...">1-Click Create Follow-Up Fields in Close</button>
    </form>
    <button type="button" class="secondary xs" data-copy="{_esc(close_hook_url)}">{ICONS["copy"]} Copy Webhook URL</button>
  </div>
</div>

<div class="card" id="step-fathom">
  <div class="card-head">
    <div>
      <h2>{step_badge(3, fathom_ok)} Connect Fathom</h2>
      <p class="sub">Sends call transcripts automatically as soon as a sales call ends.</p>
    </div>
    {badge(fathom_ok)}
  </div>
  <div class="row" style="margin-bottom:10px">
    <a class="btn soft" href="https://fathom.video/customize" target="_blank" rel="noopener">Open Fathom Settings {ICONS["ext"]}</a>
    <a class="btn secondary" href="https://developers.fathom.ai/" target="_blank" rel="noopener">Fathom API Docs {ICONS["ext"]}</a>
  </div>
  <div class="copy-box">
    <div><span class="muted" style="font-size:12px;display:block">Your Fathom Webhook URL (paste this in Fathom):</span><code>{_esc(fathom_hook_url)}</code></div>
    <button type="button" class="secondary sm" data-copy="{_esc(fathom_hook_url)}">{ICONS["copy"]} Copy URL</button>
  </div>
  <details class="guide">
    <summary>{ICONS["help"]} Where do I find my Fathom keys?</summary>
    <ol>
      <li>Click <b>Open Fathom Settings</b> above and open <b>API Access</b>.</li>
      <li>Generate an <b>API Key</b> and paste it below.</li>
      <li>Under <b>Webhooks</b>, add a webhook for <b>New Meeting Content Ready</b>.</li>
      <li>Paste the Webhook URL copied from above, then copy the <b>Webhook Secret</b> (starts with <code>whsec_</code>) and paste it below.</li>
    </ol>
  </details>
  <form method="post" action="/admin/setup/fathom">
    <div class="grid">
      {_secret_input("fathom_api_key", "Fathom API Key", s.fathom_api_key, "Paste Fathom API key (leave blank to keep current)")}
      {_secret_input("fathom_webhook_secret", "Fathom Webhook Secret", s.fathom_webhook_secret, "whsec_... (leave blank to keep current)")}
    </div>
    <div class="action-bar">
      <button class="primary" type="submit" data-busy="Testing Fathom...">Save &amp; Test Fathom</button>
    </div>
  </form>
</div>

<div class="card" id="step-ai">
  <div class="card-head">
    <div>
      <h2>{step_badge(4, llm_ok)} AI Brain &amp; Safety Mode</h2>
      <p class="sub">Choose your AI provider and control whether messages send live or stay as drafts.</p>
    </div>
    {badge(llm_ok)}
  </div>
  <div class="presets">
    <span class="muted" style="align-self:center;font-size:12.5px;font-weight:600">1-Click Provider Preset:</span>
    {preset_btns}
  </div>
  <details class="guide">
    <summary>{ICONS["help"]} Where do I get an AI API key?</summary>
    <ol>
      <li>Pick a provider above (click a preset button to auto-fill its settings).</li>
      {preset_links}
      <li>Create a new API key, paste it in <b>AI API Key</b> below, and click <b>Save Settings</b>.</li>
    </ol>
  </details>
  <form method="post" action="/admin/setup/safety">
    <div class="grid">
      <div class="field">
        <label>Safety Mode</label>
        <select name="pilot_draft_only">
          <option value="true" {"selected" if s.pilot_draft_only else ""}>Draft-Only Pilot (safe: blocks all live sends)</option>
          <option value="false" {"selected" if not s.pilot_draft_only else ""}>Live Sends Enabled (uses each closer's toggle)</option>
        </select>
      </div>
      {_secret_input("llm_api_key", "AI API Key", s.llm_api_key, "sk-... (leave blank to keep current)")}
      <div class="field">
        <label>AI Provider</label>
        <select name="llm_provider">
          <option value="openai" {"selected" if s.llm_provider == "openai" else ""}>OpenAI / DeepSeek / OpenRouter (OpenAI-compatible)</option>
          <option value="anthropic" {"selected" if s.llm_provider == "anthropic" else ""}>Anthropic (Claude)</option>
        </select>
      </div>
      <div class="field">
        <label>API Base URL <span class="hint">Optional</span></label>
        <input name="llm_base_url" value="{_esc(s.llm_base_url or '')}" placeholder="Leave blank for OpenAI/Anthropic">
      </div>
      <div class="field">
        <label>Closer Drafts Model</label>
        <input name="llm_model_closer" value="{_esc(s.llm_model_closer)}">
      </div>
      <div class="field">
        <label>CEO Brief Model</label>
        <input name="llm_model_pm" value="{_esc(s.llm_model_pm)}">
      </div>
    </div>
    <div class="action-bar">
      <button class="primary" type="submit" data-busy="Saving...">Save Settings</button>
    </div>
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
            errs.append("Connect Close in Connections to pull Close users.")
        if deps.settings.slack_bot_token.removeprefix("xoxb-"):
            try:
                cursor = None
                members: list[dict] = []
                for _ in range(10):
                    kw_u: dict[str, Any] = {"limit": 200}
                    if cursor:
                        kw_u["cursor"] = cursor
                    resp = await deps.slack.users_list(**kw_u)
                    members.extend(resp.get("members", []))
                    cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                    if not cursor:
                        break
                slack_users = [u for u in members if not u.get("deleted") and not u.get("is_bot")]
            except Exception as e:
                errs.append(f"Slack users: {e}")
        else:
            errs.append("Connect Slack in Connections to pull Slack users.")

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
                btns.append(f'<span class="pill ok">{ICONS["check"]}Closer</span>')
            elif sid:
                label = "1-Click Import Closer" if cid else "Import Closer (Slack Pilot)"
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
                f'<tr><td><div class="person"><span class="avatar">{_esc(_initials(name))}</span>'
                f'<div><b>{_esc(name)}</b><div class="muted" style="font-size:12px">{_esc(email)}</div></div></div></td>'
                f"<td><code>{_esc(cid or '-')}</code></td><td><code>{_esc(sid or '-')}</code></td>"
                f"<td>{_esc(tz)}</td><td>{''.join(btns)}</td></tr>"
            )
        err_note = "".join(f'<div class="msg err">{_esc(e)}</div>' for e in errs)
        import_html = (
            f'<div style="margin-top:14px">{err_note}'
            f"<table><thead><tr><th>Person</th><th>Close ID</th><th>Slack ID</th><th>Timezone</th><th>Action</th></tr></thead>"
            f"<tbody>{''.join(rows) or '<tr><td colspan=5 class=empty>No users found.</td></tr>'}</tbody></table></div>"
        )

    mgr_rows = "".join(
        f'<tr><td><div class="person"><span class="avatar">{_esc(_initials(m.name))}</span>'
        f"<b>{_esc(m.name)}</b></div></td><td><code>{_esc(m.slug)}</code></td><td><code>{_esc(m.slack_user_id)}</code></td>"
        f'<td><form method="post" action="/admin/remove-manager" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(m.slug)}">'
        f'<button class="danger sm" type="submit">Remove</button></form></td></tr>'
        for m in roster.managers
    )
    rep_rows = "".join(
        f'<tr><td><div class="person"><span class="avatar">{_esc(_initials(r.name))}</span>'
        f'<div><b>{_esc(r.name)}</b><div class="muted" style="font-size:12px">{_esc(r.email)}</div></div></div></td>'
        f'<td><code>{_esc(r.close_user_id)}</code><br><code style="margin-top:3px;display:inline-block">{_esc(r.slack_user_id)}</code></td>'
        f"<td>{_esc(r.timezone)}<div class=\"muted\" style=\"font-size:12px\">EOD {r.eod_hour_local}:00</div></td>"
        f'<td><div class="row">'
        f'<form method="post" action="/admin/toggle-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}"><input type="hidden" name="field" value="pilot_draft_only">'
        f'<button class="sm {"secondary" if r.pilot_draft_only else "primary"}" type="submit">'
        f'{"Draft-Only" if r.pilot_draft_only else "Live Sends"}</button></form>'
        f'<form method="post" action="/admin/toggle-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}"><input type="hidden" name="field" value="active">'
        f'<button class="sm {"secondary" if not r.active else "soft"}" type="submit">'
        f'{"Active" if r.active else "Paused"}</button></form>'
        f'<form method="post" action="/admin/remove-closer" style="display:inline">'
        f'<input type="hidden" name="slug" value="{_esc(r.slug)}">'
        f'<button class="danger sm" type="submit">Remove</button></form></div></td>'
        f'<td><a class="btn secondary sm" href="/admin?tab=playbooks&file={quote(r.voice_file)}">Edit Voice</a></td></tr>'
        for r in roster.reps
    )
    return f"""
<div class="card hero">
  <div class="card-head">
    <div>
      <h2>1-Click Team Import (Close + Slack)</h2>
      <p class="sub">Matches your Close and Slack rosters by email automatically so you never copy IDs by hand.</p>
    </div>
    <a class="btn primary" href="/admin?tab=team&discover=1">Load Users from Close &amp; Slack</a>
  </div>
  {import_html}
</div>
<div class="card">
  <div class="card-head"><h2>Closers</h2><span class="pill">{len(roster.reps)} total</span></div>
  <table><thead><tr><th>Closer</th><th>Close / Slack ID</th><th>Schedule</th><th>Controls</th><th>Voice</th></tr></thead>
  <tbody>{rep_rows or '<tr><td colspan="5" class="empty">No closers yet. Click Load Users above to import in 1 click.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <div class="card-head"><h2>Managers (Revenue Approvers)</h2><span class="pill">{len(roster.managers)} total</span></div>
  <table><thead><tr><th>Name</th><th>Slug</th><th>Slack ID</th><th>Action</th></tr></thead>
  <tbody>{mgr_rows or '<tr><td colspan="4" class="empty">No managers yet.</td></tr>'}</tbody></table>
</div>
<div class="card">
  <details class="guide" style="margin:0"><summary>Manual fallback: Add a closer or manager by hand</summary>
  <h3>Add Closer</h3>
  <form method="post" action="/admin/add-closer"><div class="grid">
    <div class="field"><label>Slug</label><input name="slug" required pattern="[a-z0-9][a-z0-9_-]+" placeholder="alex_rivera"></div>
    <div class="field"><label>Full Name</label><input name="name" required placeholder="Alex Rivera"></div>
    <div class="field"><label>Email</label><input name="email" type="email" required placeholder="alex@company.com"></div>
    <div class="field"><label>Close User ID</label><input name="close_user_id" placeholder="user_..." required></div>
    <div class="field"><label>Slack User ID</label><input name="slack_user_id" placeholder="U..." required></div>
    <div class="field"><label>Timezone</label><input name="timezone" value="America/New_York" required></div>
    <div class="field"><label>EOD Hour</label><input name="eod_hour_local" type="number" value="17" min="0" max="23" required></div>
    <div class="field"><label>Draft-Only Pilot</label><select name="pilot_draft_only"><option value="true" selected>Yes</option><option value="false">No</option></select></div>
  </div><div class="action-bar"><button class="primary" type="submit">Add Closer</button></div></form>
  <h3>Add Manager</h3>
  <form method="post" action="/admin/add-manager"><div class="grid">
    <div class="field"><label>Slug</label><input name="slug" required pattern="[a-z0-9][a-z0-9_-]+" placeholder="sarah_ceo"></div>
    <div class="field"><label>Full Name</label><input name="name" required placeholder="Sarah Chen"></div>
    <div class="field"><label>Slack User ID</label><input name="slack_user_id" placeholder="U..." required></div>
  </div><div class="action-bar"><button class="primary" type="submit">Add Manager</button></div></form>
  </details>
</div>"""


async def _render_approvals(deps: Deps, status_filter: str) -> str:
    async with deps.sessions() as s:
        q = select(ApprovalItem).order_by(ApprovalItem.created_at.desc()).limit(40)
        if status_filter != "all":
            q = q.where(ApprovalItem.status == status_filter)
        items = (await s.scalars(q)).all()

    filters = " ".join(
        f'<a class="pill {"active" if status_filter == st else ""}" '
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
                f'<div class="muted" style="margin-bottom:8px">To: <b>{_esc(", ".join(p.get("to", [])))}</b></div>'
                f'<div class="field"><label>Subject</label><input name="edited_subject" value="{_esc(p.get("subject", ""))}"></div>'
                f'<div class="field" style="margin-top:10px"><label>Message</label><textarea class="sm" name="edited_body">{_esc(p.get("body", ""))}</textarea></div>'
                f'<div class="action-bar"><button class="primary sm" type="submit">Approve &amp; Send</button></div></form>'
            ) if it.status in ("pending", "snoozed") else f'<pre>Subject: {_esc(p.get("subject"))}\n\n{_esc(p.get("body"))}</pre>'
        elif it.action_type == "send_sms":
            body_html = (
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/approve">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}">'
                f'<div class="field"><label>SMS to {_esc(p.get("remote_phone"))}</label>'
                f'<textarea class="sm" name="edited_body">{_esc(p.get("text", ""))}</textarea></div>'
                f'<div class="action-bar"><button class="primary sm" type="submit">Approve &amp; Send</button></div></form>'
            ) if it.status in ("pending", "snoozed") else f'<pre>{_esc(p.get("text"))}</pre>'
        else:
            prev = p.get("preview", {})
            body_html = (
                f'<p>Amount: <b>{_usd(p.get("amount_cents", 0))}</b> &middot; '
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
                f'<div class="row">'
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/snooze" style="display:inline">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}"><button class="secondary sm" type="submit">Snooze 4h</button></form>'
                f'<form method="post" action="/admin/approvals/{_esc(it.id)}/reject" style="display:inline">'
                f'<input type="hidden" name="actor" value="{_esc(actor)}"><button class="danger sm" type="submit">Reject</button></form>'
                f"</div>"
            )
        st_cls = "ok" if it.status == "approved" else ("err" if it.status in ("rejected", "failed") else "warn")
        cards.append(
            f'<div class="card"><div class="card-head">'
            f'<div><b>{_esc(it.summary)}</b> <span class="pill {st_cls}">{_esc(it.status)}</span> '
            f'<span class="muted" style="margin-left:6px">{_esc(it.action_type)} &middot; {_esc(it.rep_slug)}</span></div>'
            f'{secondary}</div>{body_html}</div>'
        )

    rep_opts = "".join(
        f'<option value="{_esc(r.slug)}">{_esc(r.name)} ({_esc(r.slug)})</option>'
        for r in deps.ws.roster.reps
    )
    return f"""
<div class="card">
  <div class="card-head" style="margin-bottom:0">
    <h2>Approval Queue</h2>
    <div class="row">{filters}</div>
  </div>
</div>
{"".join(cards) or '<div class="card empty">No approval items matching this filter.</div>'}
<div class="card hero">
  <div class="card-head">
    <div>
      <h2>Test Live AI &amp; Slack (Sample Sales Call)</h2>
      <p class="sub">Runs a sample call transcript through your AI model (<code>{_esc(deps.settings.llm_model_closer)}</code>) using the closer's voice guide. Safe in Draft-Only mode.</p>
    </div>
  </div>
  <form method="post" action="/admin/test-ai" class="row">
    <select name="rep_slug" style="max-width:280px">{rep_opts}</select>
    <button class="secondary" type="submit" name="send_to_slack" value="0" data-busy="Running AI...">Preview Draft</button>
    <button class="primary" type="submit" name="send_to_slack" value="1" data-busy="Sending to Slack...">Run &amp; Send Card to Slack</button>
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
<form method="post" action="/admin/map-close-ids" style="margin-top:14px">
  <div class="grid">
    <div class="field"><label>Opportunity: Deposit</label>{sel("deposit_status", statuses, wf.close_opportunity_statuses.get("deposit", ""), "label")}</div>
    <div class="field"><label>Opportunity: Closed Won</label>{sel("won_status", statuses, wf.close_opportunity_statuses.get("closed_won", ""), "label")}</div>
    <div class="field"><label>Lead Field: Follow-Up Bucket</label>{sel("cf_bucket", fields, wf.close_custom_fields.follow_up_bucket)}</div>
    <div class="field"><label>Lead Field: Follow-Up Date</label>{sel("cf_date", fields, wf.close_custom_fields.follow_up_date)}</div>
    <div class="field"><label>Lead Field: No-Show Count</label>{sel("cf_noshow", fields, wf.close_custom_fields.no_show_count)}</div>
    <div class="field"><label>Activity: Strategy Call</label>{sel("act_strategy", acts, wf.close_custom_activity_types.get("strategy_call", ""))}</div>
    <div class="field"><label>Activity: No-Show</label>{sel("act_noshow", acts, wf.close_custom_activity_types.get("no_show", ""))}</div>
    <div class="field"><label>Activity: Cancellation</label>{sel("act_cancel", acts, wf.close_custom_activity_types.get("cancellation", ""))}</div>
    <div class="field"><label>Activity: Deposit</label>{sel("act_deposit", acts, wf.close_custom_activity_types.get("deposit", ""))}</div>
  </div>
  <div class="action-bar"><button class="primary" type="submit">Save Close Mapping</button></div>
</form>"""
        except Exception as e:
            mapper_html = f'<div class="msg err" style="margin-top:10px">Could not load Close IDs: {_esc(e)}</div>'

    links = " ".join(
        f'<a class="pill {"active" if p == file else ""}" '
        f'href="/admin?tab=playbooks&file={quote(p)}">{_esc(label)}</a>'
        for p, label in editable
    )
    return f"""
<div class="card">
  <div class="card-head">
    <div>
      <h2>Close Field &amp; Status Mapper</h2>
      <p class="sub">Pick your Close statuses, custom fields, and activities from live dropdowns instead of editing IDs by hand.</p>
    </div>
    <a class="btn soft" href="/admin?tab=playbooks&load_close=1">Load Close Dropdowns</a>
  </div>
  {mapper_html}
</div>
<div class="card">
  <div class="row" style="margin-bottom:14px">{links}</div>
  <div class="card-head"><h2>Editing <code>{_esc(file)}</code></h2></div>
  <form method="post" action="/admin/save-file">
    <input type="hidden" name="file" value="{_esc(file)}">
    <textarea name="content">{_esc(content)}</textarea>
    <div class="action-bar"><button class="primary" type="submit" data-busy="Saving...">Validate &amp; Save</button></div>
  </form>
</div>"""


def build_admin_router(get_deps: Callable[[], Deps], reload_runtime: Callable[[], None] | None = None) -> APIRouter:
    router = APIRouter(prefix="/admin")
    do_reload = reload_runtime or (lambda: None)

    @router.get("/app.js")
    async def admin_js() -> Response:
        return Response(APP_JS, media_type="application/javascript", headers={"Cache-Control": "public, max-age=3600"})

    @router.get("/login", response_model=None)
    async def login_page(request: Request, err: str = "", next: str = "") -> Response:
        deps = get_deps()
        target = _safe_next(next)
        if deps.settings.admin_password and _is_authenticated(request, deps.settings.admin_password):
            return RedirectResponse(target, status_code=303)
        banner = f'<div class="msg err">{_esc(err)}</div>' if err else ""
        if not deps.settings.admin_password:
            form_html = (
                '<div class="msg warn">Admin sign-in is disabled because <code>ADMIN_PASSWORD</code> is not set. '
                "Add <code>ADMIN_PASSWORD=your-password</code> to <code>.env</code> and restart the server.</div>"
            )
        else:
            form_html = f"""{banner}
  <form method="post" action="/admin/login">
    <input type="hidden" name="next" value="{_esc(target)}">
    <div class="field">
      <label>Admin Password</label>
      <div class="input-wrap">
        <input name="password" type="password" required autofocus autocomplete="current-password" placeholder="Enter your password">
        <button type="button" class="eye-btn" data-toggle-pw>Show</button>
      </div>
    </div>
    <p style="margin:16px 0 0"><button class="primary" type="submit" style="width:100%" data-busy="Signing in...">Sign In</button></p>
  </form>"""
        doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign In - Closer Co-Pilot</title><style>{CSS}</style>
<script src="/admin/app.js" defer></script></head><body>
<div class="login-bg">
  <div class="login-card">
    <div class="brand-mark">{ICONS["lock"]}</div>
    <h1>Closer Co-Pilot Sign In</h1>
    <p class="muted" style="margin:0 0 18px">Sign in to manage connections, team, and approvals.</p>
    {form_html}
  </div>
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
        target = _safe_next(f.get("next", ""))
        if not secrets.compare_digest(f.get("password", ""), deps.settings.admin_password):
            _record_auth_failure(request)
            qs = f"err=Incorrect+password" + (f"&next={quote(target, safe='')}" if target != "/admin" else "")
            return RedirectResponse(f"/admin/login?{qs}", status_code=303)
        resp = RedirectResponse(target, status_code=303)
        is_https = (
            _base_url(request).startswith("https://")
            or request.headers.get("origin", "").startswith("https://")
        )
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
            loc = "/admin/login"
            if request.url.query:
                loc = f"/admin/login?next={quote(f'/admin?{request.url.query}', safe='')}"
            return RedirectResponse(loc, status_code=303)
        check_admin_auth(request, deps.settings.admin_password)
        async with deps.sessions() as s:
            pending_count = len((await s.scalars(
                select(ApprovalItem.id).where(ApprovalItem.status == "pending")
            )).all())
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
        return _page(deps, tab, body, msg, err, pending_count=pending_count)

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
        updates: dict[str, str] = {
            "PILOT_DRAFT_ONLY": "true" if f.get("pilot_draft_only") == "true" else "false",
            "LLM_MODEL_CLOSER": f.get("llm_model_closer", "").strip() or deps.settings.llm_model_closer,
            "LLM_MODEL_PM": f.get("llm_model_pm", "").strip() or deps.settings.llm_model_pm,
        }
        if f.get("llm_api_key", "").strip():
            updates["LLM_API_KEY"] = f["llm_api_key"].strip()
        if f.get("llm_provider") in ("openai", "anthropic"):
            updates["LLM_PROVIDER"] = f["llm_provider"]
        if "llm_base_url" in f:
            updates["LLM_BASE_URL"] = f["llm_base_url"].strip()
        update_env(updates)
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
            active_reps = [r for r in deps.ws.roster.reps if r.active]
            meetings_cache = None
            if deps.close_ready and active_reps:
                win_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
                win_end = win_start + timedelta(days=3)
                meetings_cache = await deps.close.list_meetings(starts_after=win_start, ends_before=win_end)
            for rep in active_reps:
                m = (await reporting.rep_eod_metrics(deps, rep.slug, today, meetings_cache=meetings_cache)).model_dump()
                await reporting._upsert_report(deps, today, rep.slug, "rep_eod", metrics_json=m)
            inputs = await reporting.ceo_brief_inputs(deps, today, utcnow())
            from set_sails.agents import pm_agent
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
            return _page(deps, "approvals", '<div class="card"><a class="btn primary" href="/admin?tab=team">Add a closer first</a></div>',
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
            from set_sails.agents.rep_agent import PURPOSES, SHAPES, SYSTEM
            from set_sails.workflows.resource_matcher import pick_resources

            resources = await pick_resources(deps, "lead_test", [card.model_dump()], card.call_type)
            system = SYSTEM.format(
                channel="email", voice=deps.ws.text(rep.voice_file),
                writing=deps.ws.text("skills/message_writing.md"),
                products=deps.ws.text("playbooks/products.md"),
                picking=deps.ws.text("skills/resource_picking.md"), shape=SHAPES["email"],
            )
            user = json.dumps({
                "task": PURPOSES["post_call_recap"], "closer_name": rep.name,
                "lead": {"display_name": "Sam (Test Lead)", "contacts": [{"emails": [{"email": "sam@example.com"}]}]},
                "recent_activity": [], "call_cards": [card.model_dump()], "next_call_booked": False,
                "follow_up_bucket": None, "candidate_resources": [r.model_dump() for r in resources],
            })
            from set_sails.integrations.llm_client import resolve_model

            draft = await deps.llm.complete_json(resolve_model(deps.settings, deps.settings.llm_model_closer), system, user)
        except Exception as e:
            return _page(deps, "approvals", '<div class="card"><a class="btn secondary" href="/admin?tab=approvals">Back</a></div>',
                         err=f"LLM call failed: {type(e).__name__}: {e}")
        slack_note = ""
        if f.get("send_to_slack") == "1":
            if not deps.settings.slack_bot_token.removeprefix("xoxb-"):
                slack_note = '<div class="msg err">Slack is not connected yet. Connect Slack in Connections first.</div>'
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
                        f"Click Approve, Edit, Reject, Snooze, or Flag in Slack to test!</div>"
                    )
                except Exception as e:
                    slack_note = f'<div class="msg err">Draft generated, but Slack DM failed: {_esc(e)}</div>'
        body = f"""{slack_note}
<div class="card"><div class="card-head"><h2>1. Compacted Call Card</h2></div>
<pre>{_esc(card.model_dump_json(indent=2))}</pre></div>
<div class="card"><div class="card-head"><h2>2. Drafted Follow-Up Email ({_esc(rep.name)})</h2></div>
<p><b>Subject:</b> {_esc(draft.get("subject"))}</p>
<p><b>Resource picked:</b> <code>{_esc(draft.get("resource_id"))}</code></p>
<pre>{_esc(draft.get("body"))}</pre>
<div class="action-bar"><a class="btn secondary" href="/admin?tab=approvals">Back to Approvals</a></div></div>"""
        return _page(deps, "approvals", body, msg=f"Live LLM test succeeded with {deps.settings.llm_model_closer}")

    return router
