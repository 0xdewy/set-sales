#!/usr/bin/env python3
"""Local CLI for the closer skill. Standard library only.

    closer.py status | init --rep "Name" [--crm none|close_api|close_mcp|set_sails_mcp]
    closer.py connect [--rep "Name"] [--timeout 300] [--detach]
    closer.py auth --close-key <key> | --stdin [--no-verify]
    closer.py calls [--rep "Name"] [--hours 24]
    closer.py stale [--rep "Name"] [--hours 48]
    closer.py lead <lead_id>
    closer.py log --lead "Name" --outcome won|lost|disqualified|no_show [--tier ...] [--archetype ...] [--blocker ...] [--winning-line ...]
    closer.py brain [--archetype ...]
    closer.py install [--target all|claude|codex|antigravity] [--bin] [--uninstall]
    closer.py remind 25m "Check Fathom recap for Marcus" [--open page.html]
    closer.py remind-call <starts_at_iso> "Lead Name" [--open brief.html] [--minutes-before 10]
    closer.py list | check | cancel <id>
    closer.py brief brief.json > brief.html
    closer.py battleplan plan.json [--html out.html] [--open]
    closer.py postcall <transcript> --lead "Name" [--tier ...] [--outcome ...] [--proof-url ...] [--next-step ...] [--html out.html] [--open] [--save-brain]
    closer.py view page.html
    closer.py teardown <transcript_or_dir> [--html out.html] [--json out.json] [--open]
    closer.py extract-personas <transcript_dir> --out personas.json
    closer.py arena <playbook1.md> [playbook2.md ...] [--personas p.json] [--turns 8] [--html out.html] [--open]
    closer.py roleplay [persona_id] [--personas p.json] [--turns 10]
"""
import argparse
import base64
import concurrent.futures
from datetime import datetime, timedelta, timezone
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)
DEFAULT_PLAYBOOK = os.path.join(SKILL_DIR, "playbook.md")
DEFAULT_PERSONAS = os.path.join(SKILL_DIR, "samples", "personas.json")
sys.path.insert(0, SCRIPT_DIR)

DATA_DIR = os.environ.get("CLOSER_HOME") or os.path.expanduser("~/.closer")
STORE = os.path.join(DATA_DIR, "reminders.json")
PROFILE = os.path.join(DATA_DIR, "profile.json")
CREDS = os.path.join(DATA_DIR, "credentials.json")
CONNECT_STATE = os.path.join(DATA_DIR, "connect.json")
BRIEFS_DIR = os.path.join(DATA_DIR, "briefs")
BRAIN_STORE = os.path.join(DATA_DIR, "brain.json")
CLOSE_API_BASE = "https://api.close.com/api/v1"
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
HARNESS_TARGETS = {
    "claude": "~/.claude/skills/closer",
    "codex": "~/.codex/skills/closer",
    "antigravity": "~/.gemini/skills/closer",
}


def seconds(text):
    raw = str(text or "").strip().lower()
    if len(raw) < 2 or raw[-1] not in UNITS:
        raise ValueError(f"Invalid delay '{text}'. Use e.g. 30s, 10m, 2h, 1d.")
    qty = int(raw[:-1])
    if qty <= 0:
        raise ValueError(f"Delay must be positive: '{text}'")
    return qty * UNITS[raw[-1]]


def load():
    try:
        with open(STORE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save(items):
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    with open(STORE, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)


def _expand_path(path):
    return os.path.expanduser(str(path)) if path else path


def _file_uri(path):
    return pathlib.Path(_expand_path(path)).resolve().as_uri()


def _win_no_window_kwargs():
    if platform.system() == "Windows":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _powershell_exe(prefer_winps=False):
    if prefer_winps:
        return shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def _win_pythonw_exe():
    if platform.system() == "Windows":
        cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return sys.executable


def _ps_encoded(script):
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _ps_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def load_profile():
    try:
        with open(PROFILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_profile(data):
    os.makedirs(os.path.dirname(PROFILE), exist_ok=True)
    with open(PROFILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_close_key():
    env_key = os.environ.get("CLOSE_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        with open(CREDS, encoding="utf-8") as f:
            return str(json.load(f).get("close_api_key", "")).strip()
    except (OSError, ValueError):
        return ""


def save_close_key(api_key):
    key = api_key.strip()
    if not key:
        raise ValueError("Close API key cannot be empty")
    os.makedirs(os.path.dirname(CREDS), exist_ok=True)
    with open(CREDS, "w", encoding="utf-8") as f:
        json.dump({"close_api_key": key}, f, indent=2)
    if platform.system() != "Windows":
        os.chmod(CREDS, 0o600)
    prof = load_profile()
    if prof is not None:
        prof["crm"] = "close_api"
        prof["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        save_profile(prof)


def close_get(path, params=None, api_key=None):
    """Read-only GET request to Close CRM API v1 (stdlib only)."""
    key = (api_key or load_close_key()).strip()
    if not key:
        raise RuntimeError("No Close API key configured. Run `closer auth --close-key <key>` or set CLOSE_API_KEY.")
    url = CLOSE_API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    token = base64.b64encode(f"{key}:".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Close API HTTP {e.code} on {path}: {body}") from e


def _parse_iso(value):
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def fetch_upcoming_calls(rep=None, hours=24, api_key=None):
    now = datetime.now(timezone.utc)
    start_window = now - timedelta(minutes=30)
    end_window = now + timedelta(hours=hours)
    created_since = (now - timedelta(days=60)).isoformat()

    rep_user_ids = set()
    rep_q = (rep or "").strip().lower()
    if rep_q:
        try:
            users = close_get("/user/", api_key=api_key).get("data", [])
            for u in users:
                full = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip().lower()
                email = str(u.get("email", "")).lower()
                if rep_q in full or rep_q in email:
                    rep_user_ids.add(u["id"])
        except RuntimeError:
            pass

    raw = []
    skip = 0
    for _ in range(5):
        page = close_get(
            "/activity/meeting/",
            params={"_limit": 100, "_skip": skip, "date_created__gte": created_since},
            api_key=api_key,
        )
        raw.extend(page.get("data", []))
        if not page.get("has_more"):
            break
        skip += 100

    upcoming = []
    for m in raw:
        starts = m.get("starts_at")
        if not starts:
            continue
        try:
            dt = _parse_iso(starts)
        except ValueError:
            continue
        if not (start_window <= dt <= end_window):
            continue
        if rep_q:
            attendees = " ".join(
                f"{a.get('name', '')} {a.get('email', '')}" for a in m.get("attendees", [])
            ).lower()
            if m.get("user_id") not in rep_user_ids and rep_q not in attendees:
                continue
        upcoming.append(m)

    upcoming.sort(key=lambda m: m.get("starts_at", ""))
    top_upcoming = upcoming[:10]
    lead_ids = list(dict.fromkeys(m.get("lead_id") for m in top_upcoming if m.get("lead_id")))
    lead_map = {}

    def _fetch_one(lid):
        try:
            lead = close_get(f"/lead/{lid}/", api_key=api_key)
            return lid, (lead.get("display_name") or lead.get("name") or "", lead.get("status_label") or "")
        except RuntimeError:
            return lid, ("", "")

    if len(lead_ids) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(lead_ids))) as pool:
            for lid, pair in pool.map(_fetch_one, lead_ids):
                lead_map[lid] = pair
    elif len(lead_ids) == 1:
        lid, pair = _fetch_one(lead_ids[0])
        lead_map[lid] = pair

    calls = []
    for m in top_upcoming:
        lead_id = m.get("lead_id")
        lead_name, lead_status = lead_map.get(lead_id, ("", ""))
        calls.append({
            "meeting_id": m.get("id"),
            "lead_id": lead_id,
            "lead_name": lead_name,
            "lead_status": lead_status,
            "title": m.get("title") or "Call",
            "starts_at": m.get("starts_at"),
            "ends_at": m.get("ends_at"),
            "attendees": [a.get("email") or a.get("name") for a in m.get("attendees", []) if a.get("email") or a.get("name")],
        })
    return {"count": len(calls), "window_hours": hours, "rep_filter": rep or None, "calls": calls}


_URL_RE = re.compile(r"https?://[^\s<>\"'()]+")
_MEETING_HOST_RE = re.compile(r"https?://(?:[\w.-]+\.)?(?:zoom\.us|meet\.google\.com|teams\.microsoft\.com)/[^\s<>\"'()]+", re.I)
_LINKEDIN_RE = re.compile(r"https?://(?:[\w.-]+\.)?linkedin\.com/[^\s<>\"'()]+", re.I)


def _clean_url(url):
    return url.rstrip(".,;:!?)]}")


def _extract_lead_signals(lead, acts):
    meeting_links = []
    seen_meetings = set()
    linkedin_urls = []
    seen_li = set()

    def _scan(text, source):
        if not text:
            return
        for m in _MEETING_HOST_RE.findall(str(text)):
            u = _clean_url(m)
            if u not in seen_meetings:
                seen_meetings.add(u)
                meeting_links.append({"url": u, "source": source})
        for m in _LINKEDIN_RE.findall(str(text)):
            u = _clean_url(m)
            if u not in seen_li:
                seen_li.add(u)
                linkedin_urls.append(u)

    _scan(lead.get("url") or "", "lead_url")
    for k, v in (lead.get("custom") or {}).items():
        _scan(v, f"custom:{k}")
    for c in lead.get("contacts") or []:
        for u in c.get("urls") or []:
            _scan(u.get("url") if isinstance(u, dict) else u, "contact")
    for a in acts:
        atype = a.get("_type") or "activity"
        for field in ("location", "subject", "title", "note", "body_text", "text"):
            _scan(a.get(field) or "", atype)

    warnings = []
    if len(meeting_links) > 1:
        warnings.append(
            f"Conflicting meeting links found ({len(meeting_links)}): "
            + " | ".join(f"{x['source']}: {x['url']}" for x in meeting_links[:3])
        )
    today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_sms = [a for a in acts if a.get("_type") == "SMS" and str(a.get("date_created") or "").startswith(today_prefix)]
    if today_sms:
        snippet = (today_sms[0].get("text") or "").strip()[:140]
        if snippet:
            warnings.append(f"Same-day SMS sent/received: \"{snippet}\"")

    contacts = [c for c in (lead.get("contacts") or []) if isinstance(c, dict)]
    primary = {}
    if contacts:
        c0 = contacts[0]
        email = ""
        phone = ""
        for c in contacts:
            if not email:
                for e in c.get("emails") or []:
                    if isinstance(e, dict) and e.get("email"):
                        email = str(e["email"]).strip()
                        break
            if not phone:
                for p in c.get("phones") or []:
                    if isinstance(p, dict) and p.get("phone"):
                        phone = str(p["phone"]).strip()
                        break
            if email and phone:
                break
        primary = {
            "name": c0.get("name") or "",
            "title": c0.get("title") or "",
            "email": email,
            "phone": phone,
        }
    if not primary.get("phone"):
        warnings.append("No phone number on primary contact — ask for a backup number if Zoom fails.")

    return {
        "primary_contact": primary,
        "meeting_links": meeting_links,
        "conflicting_meeting_links": len(meeting_links) > 1,
        "linkedin_urls": linkedin_urls,
        "warnings": warnings,
    }


def fetch_lead_context(lead_id, api_key=None):
    lead = close_get(f"/lead/{lead_id}/", api_key=api_key)
    acts = close_get("/activity/", params={"lead_id": lead_id, "_limit": 25}, api_key=api_key).get("data", [])
    summary_acts = []
    for a in acts:
        body = a.get("note") or a.get("body_text") or a.get("text") or ""
        entry = {
            "type": a.get("_type"),
            "direction": a.get("direction") or "",
            "date": a.get("date_created") or a.get("activity_at") or a.get("starts_at"),
            "subject": a.get("subject") or a.get("title") or "",
            "note": str(body)[:1500],
        }
        if a.get("location"):
            entry["location"] = a.get("location")
        summary_acts.append(entry)
    signals = _extract_lead_signals(lead, acts)
    brain = query_brain()
    return {
        "id": lead.get("id"),
        "close_url": f"https://app.close.com/lead/{lead_id}/",
        "name": lead.get("display_name") or lead.get("name"),
        "status": lead.get("status_label"),
        "primary_contact": signals["primary_contact"],
        "meeting_links": signals["meeting_links"],
        "conflicting_meeting_links": signals["conflicting_meeting_links"],
        "linkedin_urls": signals["linkedin_urls"],
        "warnings": signals["warnings"],
        "cockpit_template": {
            "title": f"{lead.get('display_name') or lead.get('name') or 'Lead'} — Call",
            "subtitle": signals["primary_contact"].get("title") or "",
            "starts_at": "",
            "verdict": "VERIFY FIT",
            "verdict_note": "",
            "meeting_links": [{"label": x["source"], "url": x["url"]} for x in signals["meeting_links"]],
            "close_url": f"https://app.close.com/lead/{lead_id}/",
            "linkedin_url": signals["linkedin_urls"][0] if signals["linkedin_urls"] else "",
            "phone": signals["primary_contact"].get("phone") or "",
            "alerts": signals["warnings"],
            "meta": {"Comp": "", "Region / Visa": "", "Target Tier": "", "Buyer Style": ""},
            "focus_rule": "",
            "opener": "",
            "xray": {"stated_vs_real": "", "buyer_style": "", "facts": []},
            "questions": [],
            "branches": [],
            "offer": {"recommended": "", "downsell": "", "disqualify": ""},
            "roi": {"current_comp": 0, "target_comp": 0, "price": 0},
            "objections": [],
            "resources": [],
            "brain_tips": [w["line"] for w in brain.get("winning_lines", [])[-3:]],
        },
        "contacts": [
            {
                "name": c.get("name"),
                "title": c.get("title"),
                "emails": [e.get("email") for e in c.get("emails", [])],
                "phones": [p.get("phone") for p in c.get("phones", [])],
            }
            for c in lead.get("contacts", [])
        ],
        "custom": lead.get("custom", {}),
        "opportunities": [
            {
                "status": o.get("status_label"),
                "value": o.get("value_formatted") or o.get("value"),
                "note": o.get("note", ""),
            }
            for o in lead.get("opportunities", [])
        ],
        "recent_activities": summary_acts,
    }


def fetch_stale_deals(rep=None, stale_hours=48, max_days=21, api_key=None):
    """Find active opportunities untouched for stale_hours..max_days."""
    now = datetime.now(timezone.utc)
    rep_user_ids = set()
    rep_q = (rep or "").strip().lower()
    if rep_q:
        try:
            for u in close_get("/user/", api_key=api_key).get("data", []):
                full = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip().lower()
                email = str(u.get("email", "")).lower()
                if rep_q in full or rep_q in email:
                    rep_user_ids.add(u["id"])
        except RuntimeError:
            pass
    opps = []
    skip = 0
    base_params = {"status_type": "active", "_limit": 100}
    if len(rep_user_ids) == 1:
        base_params["user_id"] = next(iter(rep_user_ids))
    for _ in range(3):
        page = close_get("/opportunity/", params={**base_params, "_skip": skip}, api_key=api_key)
        opps.extend(page.get("data", []))
        if not page.get("has_more"):
            break
        skip += 100
    stale = []
    for o in opps:
        if rep_user_ids and o.get("user_id") not in rep_user_ids:
            continue
        updated = o.get("date_updated") or o.get("date_created")
        if not updated:
            continue
        try:
            dt = _parse_iso(updated)
        except ValueError:
            continue
        age_hours = (now - dt).total_seconds() / 3600.0
        if not (stale_hours <= age_hours <= max_days * 24):
            continue
        lead_id = o.get("lead_id") or ""
        stale.append({
            "lead_id": lead_id,
            "lead_name": o.get("lead_name") or lead_id,
            "status": o.get("status_label") or "",
            "value": o.get("value_formatted") or o.get("value") or "",
            "hours_stale": round(age_hours, 1),
            "note": (o.get("note") or "")[:300],
            "close_url": f"https://app.close.com/lead/{lead_id}/" if lead_id else "",
        })
    stale.sort(key=lambda x: x["hours_stale"], reverse=True)
    return {"count": len(stale), "stale_hours": stale_hours, "deals": stale[:15]}


def load_brain():
    try:
        with open(BRAIN_STORE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_brain(entries):
    os.makedirs(os.path.dirname(BRAIN_STORE), exist_ok=True)
    with open(BRAIN_STORE, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2)


def log_call_outcome(lead, outcome, tier="", archetype="general", blocker="", winning_line="", missed_question="", lead_id="", notes=""):
    entries = load_brain()
    entry = {
        "id": f"call-{int(time.time())}-{len(entries) + 1}",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "lead": lead,
        "lead_id": lead_id,
        "outcome": outcome.strip().lower(),
        "tier": tier,
        "archetype": (archetype or "general").strip().lower(),
        "blocker": blocker.strip(),
        "winning_line": winning_line.strip(),
        "missed_question": missed_question.strip(),
        "notes": notes.strip(),
    }
    entries.append(entry)
    save_brain(entries)
    return entry


def query_brain(archetype=None):
    entries = load_brain()
    arch_q = (archetype or "").strip().lower()
    filtered = [e for e in entries if not arch_q or arch_q in (e.get("archetype") or "").lower()]
    counts = {}
    blockers = {}
    missed = {}
    winning_lines = []
    for e in filtered:
        out = e.get("outcome") or "unknown"
        counts[out] = counts.get(out, 0) + 1
        if e.get("blocker"):
            b = e["blocker"]
            blockers[b] = blockers.get(b, 0) + 1
        if e.get("missed_question"):
            m = e["missed_question"]
            missed[m] = missed.get(m, 0) + 1
        if e.get("winning_line"):
            winning_lines.append({
                "archetype": e.get("archetype", "general"),
                "outcome": out,
                "tier": e.get("tier", ""),
                "line": e["winning_line"],
            })
    return {
        "total_logged": len(filtered),
        "archetype_filter": archetype or None,
        "outcomes": counts,
        "top_blockers": sorted(blockers.items(), key=lambda kv: kv[1], reverse=True)[:5],
        "frequent_misses": sorted(missed.items(), key=lambda kv: kv[1], reverse=True)[:5],
        "winning_lines": winning_lines[-8:],
    }


def _connect_page_html(token, rep="", error="", connected_user=""):
    title = "Connect Close CRM — Closer"
    style = (
        ":root{--bg:#0b0e14;--card:#141923;--line:#252d3d;--fg:#e8ecf4;--muted:#94a3b8;--accent:#5eead4;--err:#f87171}"
        "body{font:16px/1.55 system-ui,-apple-system,sans-serif;max-width:460px;margin:4rem auto;padding:0 1.2rem;background:var(--bg);color:var(--fg)}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:1.6rem}"
        "h1{color:var(--accent);margin:0 0 .5rem;font-size:1.5rem}p{color:var(--muted);margin:0 0 1.1rem;font-size:.95rem}"
        "label{display:block;font-size:.9rem;margin:.85rem 0 .3rem}input{width:100%;box-sizing:border-box;padding:.65rem .8rem;border-radius:8px;border:1px solid var(--line);background:#0f141e;color:var(--fg);font:inherit}"
        "button{width:100%;margin-top:1.2rem;padding:.75rem;border:0;border-radius:8px;background:var(--accent);color:#0b0e14;font-weight:700;font-size:1rem;cursor:pointer}"
        ".err{background:#2a1215;border:1px solid var(--err);color:#fecaca;border-radius:8px;padding:.65rem .8rem;margin-bottom:1rem;font-size:.9rem}"
        ".ok{color:var(--accent);font-weight:600}"
    )
    if connected_user:
        body = (
            f"<div class=card><h1>Connected</h1>"
            f"<p class=ok>Close CRM connected as {html.escape(connected_user)}.</p>"
            f"<p>You can close this tab and return to your agent.</p></div>"
        )
    else:
        err_html = f"<div class=err>{html.escape(error)}</div>" if error else ""
        body = (
            f"<div class=card><h1>Connect Close CRM</h1>"
            f"<p>Saved locally on this machine only (read-only). Never sent to chat.</p>"
            f"{err_html}"
            f"<form method=POST action=/connect>"
            f"<input type=hidden name=token value=\"{html.escape(token)}\">"
            f"<label>Your Name (optional)</label>"
            f"<input type=text name=rep value=\"{html.escape(rep)}\" placeholder=\"e.g. Jordon Eggleston\">"
            f"<label>Close API Key</label>"
            f"<input type=password name=api_key required autofocus placeholder=\"api_...\">"
            f"<button type=submit>Connect Close</button></form></div>"
        )
    return f"<!doctype html><meta charset=utf-8><title>{title}</title><style>{style}</style>{body}"


def serve_connect_form(rep="", timeout_sec=300, verify=True, open_browser=True):
    token = secrets.token_urlsafe(16)
    result = {"connected": False, "user": ""}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_html(self, body, status=200):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/":
                self.send_error(404)
                return
            self._send_html(_connect_page_html(token, rep=rep))

        def do_POST(self):
            if self.path != "/connect":
                self.send_error(404)
                return
            try:
                length = max(0, min(int(self.headers.get("Content-Length", "0")), 16384))
            except ValueError:
                length = 0
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            fields = urllib.parse.parse_qs(raw)
            if (fields.get("token") or [""])[0] != token:
                self._send_html(_connect_page_html(token, rep=rep, error="Invalid session token."), status=403)
                return
            api_key = (fields.get("api_key") or [""])[0].strip()
            rep_name = (fields.get("rep") or [rep])[0].strip()
            if not api_key:
                self._send_html(_connect_page_html(token, rep=rep_name, error="Please enter your Close API key."), status=400)
                return
            user_label = rep_name or "Close User"
            try:
                if verify:
                    me = close_get("/me/", api_key=api_key)
                    me_name = f"{me.get('first_name', '')} {me.get('last_name', '')}".strip()
                    rep_name = rep_name or me_name
                    user_label = f"{rep_name or me_name} ({me.get('email', '')})".strip()
                save_close_key(api_key)
                prof = load_profile() or {}
                if rep_name:
                    prof["rep"] = rep_name
                prof["crm"] = "close_api"
                prof["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                save_profile(prof)
            except Exception as exc:
                self._send_html(_connect_page_html(token, rep=rep_name, error=str(exc)), status=400)
                return
            result["connected"] = True
            result["user"] = user_label
            self._send_html(_connect_page_html(token, connected_user=user_label))
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    os.makedirs(os.path.dirname(CONNECT_STATE), exist_ok=True)
    with open(CONNECT_STATE, "w", encoding="utf-8") as f:
        json.dump({"url": url, "pid": os.getpid()}, f)
    if open_browser:
        webbrowser.open(url)
    timer = threading.Timer(timeout_sec, server.shutdown)
    timer.daemon = True
    timer.start()
    try:
        server.serve_forever()
    finally:
        timer.cancel()
        server.server_close()
        try:
            os.unlink(CONNECT_STATE)
        except OSError:
            pass
    return result


def launch_connect_form(rep="", timeout_sec=300, verify=True, open_browser=True):
    try:
        os.unlink(CONNECT_STATE)
    except OSError:
        pass
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "connect",
        "--timeout",
        str(timeout_sec),
    ]
    if rep:
        cmd += ["--rep", rep]
    if not verify:
        cmd.append("--no-verify")
    if not open_browser:
        cmd.append("--no-open")
    popen_kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system() == "Windows":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **popen_kwargs)
    deadline = time.time() + 3.0
    while time.time() < deadline:
        if os.path.exists(CONNECT_STATE):
            try:
                with open(CONNECT_STATE, encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("url"):
                    return {"url": data["url"], "opened": open_browser}
            except (OSError, ValueError):
                pass
        time.sleep(0.05)
    raise RuntimeError("Timed out starting local connect page")


def get_status():
    profile = load_profile()
    items = load()
    now = time.time()
    briefs = []
    stale_briefs = []
    if os.path.isdir(BRIEFS_DIR):
        candidates = [
            os.path.join(BRIEFS_DIR, name)
            for name in os.listdir(BRIEFS_DIR)
            if name.endswith(".html")
        ]
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for p in candidates[:10]:
            try:
                with open(p, encoding="utf-8", errors="ignore") as f:
                    head = f.read(200)
            except OSError:
                head = ""
            if "closer-cockpit-v2" in head:
                briefs.append(p)
            else:
                stale_briefs.append(p)
        briefs = briefs[:5]
    crm_connected = bool(load_close_key())
    state = "returning" if (profile or items or briefs or stale_briefs) else "first_run"
    return {
        "state": state,
        "platform": platform.system(),
        "crm_connected": crm_connected,
        "profile": profile,
        "reminders": {
            "pending": len(items),
            "overdue": sum(1 for i in items if i["due"] < now),
            "items": items,
        },
        "brain_entries": len(load_brain()),
        "recent_briefs": briefs,
        "stale_briefs": stale_briefs,
    }


def notify(msg):
    system = platform.system()
    if system == "Darwin":
        cmd = ["osascript", "-e", f'display notification {json.dumps(msg)} with title "Closer"']
    elif system == "Linux":
        cmd = ["notify-send", "-u", "critical", "Closer", msg]
    elif system == "Windows":
        xml_msg = html.escape(str(msg), quote=False).replace("'", "''")
        aumid = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
            f"$t = '<toast><visual><binding template=\"ToastText02\"><text id=\"1\">Closer</text><text id=\"2\">{xml_msg}</text></binding></visual></toast>';"
            "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($t);"
            "$n = [Windows.UI.Notifications.ToastNotification]::new($x);"
            f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier({_ps_quote(aumid)}).Show($n)"
        )
        cmd = [
            _powershell_exe(prefer_winps=True),
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-EncodedCommand",
            _ps_encoded(ps),
        ]
    else:
        cmd = None
    try:
        if cmd:
            subprocess.run(
                cmd,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                **_win_no_window_kwargs(),
            )
            return
    except (OSError, subprocess.SubprocessError):
        pass
    print("\a" + msg, file=sys.stderr)


def _cleanup_native(item_id):
    system = platform.system()
    try:
        if system == "Darwin":
            plist_path = os.path.expanduser(f"~/Library/LaunchAgents/com.closer.timer.{item_id}.plist")
            if os.path.exists(plist_path):
                if shutil.which("launchctl"):
                    subprocess.run(
                        ["launchctl", "unload", plist_path],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                    )
                os.unlink(plist_path)
        elif system == "Windows" and shutil.which("schtasks"):
            subprocess.run(
                ["schtasks", "/Delete", "/TN", f"Closer-{item_id}", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                **_win_no_window_kwargs(),
            )
        elif system == "Linux" and shutil.which("systemctl"):
            subprocess.run(
                ["systemctl", "--user", "stop", f"closer-{item_id}.timer"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
    except (OSError, subprocess.SubprocessError):
        pass


def fire(item):
    notify(item["msg"])
    if item.get("open"):
        webbrowser.open(_file_uri(item["open"]))
    save([i for i in load() if i["id"] != item["id"]])
    _cleanup_native(item["id"])


def fire_by_id(item_id):
    for i in load():
        if i["id"] == item_id:
            fire(i)
            return True
    return False


def _schedule_native(item, delay_sec):
    system = platform.system()
    script_path = os.path.abspath(__file__)
    if system == "Linux" and shutil.which("systemd-run"):
        try:
            subprocess.run(
                [
                    "systemd-run",
                    "--user",
                    f"--unit=closer-{item['id']}",
                    f"--on-active={max(1, int(delay_sec))}s",
                    sys.executable,
                    script_path,
                    "fire",
                    item["id"],
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return "systemd"
        except (OSError, subprocess.SubprocessError):
            return None
    if system == "Darwin" and shutil.which("launchctl") and delay_sec >= 60:
        try:
            due_lt = time.localtime(item["due"])
            label = f"com.closer.timer.{item['id']}"
            plist_dir = os.path.expanduser("~/Library/LaunchAgents")
            os.makedirs(plist_dir, exist_ok=True)
            plist_path = os.path.join(plist_dir, f"{label}.plist")
            env_xml = ""
            if os.environ.get("CLOSER_HOME"):
                env_xml = (
                    "<key>EnvironmentVariables</key><dict>"
                    f"<key>CLOSER_HOME</key><string>{html.escape(os.environ['CLOSER_HOME'])}</string>"
                    "</dict>"
                )
            plist = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                "<plist version=\"1.0\"><dict>"
                f"<key>Label</key><string>{html.escape(label)}</string>"
                "<key>ProgramArguments</key><array>"
                f"<string>{html.escape(sys.executable)}</string><string>{html.escape(script_path)}</string>"
                f"<string>fire</string><string>{html.escape(item['id'])}</string></array>"
                f"{env_xml}"
                "<key>StartCalendarInterval</key><dict>"
                f"<key>Month</key><integer>{due_lt.tm_mon}</integer>"
                f"<key>Day</key><integer>{due_lt.tm_mday}</integer>"
                f"<key>Hour</key><integer>{due_lt.tm_hour}</integer>"
                f"<key>Minute</key><integer>{due_lt.tm_min}</integer></dict>"
                "</dict></plist>"
            )
            with open(plist_path, "w", encoding="utf-8") as f:
                f.write(plist)
            subprocess.run(["launchctl", "load", plist_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return "launchd"
        except (OSError, subprocess.SubprocessError):
            return None
    if system == "Windows":
        try:
            task_name = f"Closer-{item['id']}"
            arg_str = f'"{script_path}" fire {item["id"]}'
            py_exe = _win_pythonw_exe()
            ps = (
                f"$a = New-ScheduledTaskAction -Execute {_ps_quote(py_exe)} -Argument {_ps_quote(arg_str)};"
                f"$t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddSeconds({max(1, int(delay_sec))});"
                "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;"
                f"Register-ScheduledTask -TaskName {_ps_quote(task_name)} -Action $a -Trigger $t -Settings $s -Force > $null"
            )
            subprocess.run(
                [
                    _powershell_exe(),
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-EncodedCommand",
                    _ps_encoded(ps),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                **_win_no_window_kwargs(),
            )
            return "taskscheduler"
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def remind(delay, msg, open_path=None):
    delay_sec = seconds(delay)
    due = time.time() + delay_sec
    resolved_open = os.path.abspath(_expand_path(open_path)) if open_path else None
    item = {"id": f"{int(due)}-{os.getpid()}-{secrets.token_hex(2)}", "due": due, "msg": msg, "open": resolved_open}
    save(load() + [item])
    backend = _schedule_native(item, delay_sec)
    if not backend:
        backend = "detached"
        code = (
            "import time,sys,json;sys.path.insert(0,%r);import closer;i=json.loads(sys.argv[1]);"
            "time.sleep(max(0,i['due']-time.time()));"
            "closer.fire(i) if any(x['id']==i['id'] for x in closer.load()) else None"
            % SCRIPT_DIR
        )
        popen_kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True
        subprocess.Popen([sys.executable, "-c", code, json.dumps(item)], **popen_kwargs)
    print(f"reminder [{item['id']}] set via {backend} for {time.strftime('%a %H:%M', time.localtime(due))}: {msg}")
    return item


def _remove_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
        return True
    if os.path.isdir(path):
        if platform.system() == "Windows":
            try:
                os.rmdir(path)
                return True
            except OSError:
                pass
        shutil.rmtree(path)
        return True
    return False


def _link_dir(src, dst):
    src = os.path.normpath(src)
    dst = os.path.normpath(dst)
    if platform.system() == "Windows":
        try:
            os.symlink(src, dst, target_is_directory=True)
            return "linked"
        except OSError:
            pass
        try:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", dst, src],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                **_win_no_window_kwargs(),
            )
            return "junction"
        except (OSError, subprocess.SubprocessError):
            shutil.copytree(src, dst)
            return "copied"
    os.symlink(src, dst)
    return "linked"


def install_skill(targets=None, install_bin=False, uninstall=False, home_override=None):
    selected = targets or list(HARNESS_TARGETS.keys())
    if "all" in selected:
        selected = list(HARNESS_TARGETS.keys())
    results = []
    for name in selected:
        if name not in HARNESS_TARGETS:
            raise ValueError(f"Unknown target: {name}")
        raw = HARNESS_TARGETS[name]
        dst = os.path.join(home_override, raw[2:]) if home_override else os.path.expanduser(raw)
        if uninstall:
            if _remove_path(dst):
                results.append(f"removed {dst}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _remove_path(dst)
        mode = _link_dir(SKILL_DIR, dst)
        results.append(f"{mode} {name}: {dst} -> {SKILL_DIR}")

    if install_bin:
        bin_dir = os.path.join(home_override, ".local", "bin") if home_override else os.path.expanduser("~/.local/bin")
        is_win = platform.system() == "Windows"
        bin_dst = os.path.join(bin_dir, "closer.cmd" if is_win else "closer")
        if uninstall:
            if _remove_path(bin_dst):
                results.append(f"removed {bin_dst}")
        else:
            os.makedirs(bin_dir, exist_ok=True)
            _remove_path(bin_dst)
            script_path = os.path.abspath(__file__)
            if is_win:
                with open(bin_dst, "w", encoding="utf-8", newline="\r\n") as f:
                    f.write(f'@echo off\n"{sys.executable}" "{script_path}" %*\n')
                results.append(f"installed cli wrapper: {bin_dst}")
            else:
                os.chmod(script_path, 0o755)
                os.symlink(script_path, bin_dst)
                results.append(f"linked cli: {bin_dst}")
    return results


def remind_before_call(starts_at_iso, label, open_path=None, minutes_before=10):
    """Schedule a native OS reminder N minutes before an ISO call start time."""
    dt = _parse_iso(starts_at_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    delay_sec = int((dt - now).total_seconds() - (minutes_before * 60))
    if delay_sec <= 5:
        return {"scheduled": False, "reason": "within_window_or_past", "starts_at": starts_at_iso}
    remind(f"{delay_sec}s", f"Call with {label} in {minutes_before}m", open_path=open_path)
    return {"scheduled": True, "delay_sec": delay_sec, "minutes_before": minutes_before, "starts_at": starts_at_iso}


def _safe_url(url, allow_file=False):
    raw = str(url or "").strip()
    if not raw:
        return ""
    scheme = urllib.parse.urlparse(raw).scheme.lower()
    allowed = ("http", "https", "mailto", "file") if allow_file else ("http", "https", "mailto")
    return raw if scheme in allowed else ""


_COPY_HELPER_JS = (
    "function _doCopy(text, btn, okLabel){"
    "const done=()=>{const o=btn.textContent;btn.textContent=okLabel||'Copied!';setTimeout(()=>btn.textContent=o,1300);};"
    "if(navigator.clipboard&&navigator.clipboard.writeText){"
    "navigator.clipboard.writeText(text).then(done).catch(()=>_fallbackCopy(text,done));"
    "}else{_fallbackCopy(text,done);}}"
    "function _fallbackCopy(text,cb){"
    "const ta=document.createElement('textarea');ta.value=text;ta.style.position='fixed';ta.style.opacity='0';"
    "document.body.appendChild(ta);ta.focus();ta.select();try{document.execCommand('copy');cb();}catch(e){}"
    "document.body.removeChild(ta);}"
)


def _linkify(text):
    """HTML-escape text and turn http(s):// and mailto: URLs into clickable links."""
    raw = str(text)
    parts = []
    last = 0
    for m in _URL_RE.finditer(raw):
        start, end = m.span()
        parts.append(html.escape(raw[last:start]))
        url = _clean_url(m.group(0))
        trailing = m.group(0)[len(url):]
        parsed = urllib.parse.urlparse(url)
        label = url
        if "zoom.us" in parsed.netloc:
            label = f"Zoom ({parsed.path.strip('/') or 'link'})"
        elif "meet.google.com" in parsed.netloc:
            label = f"Google Meet ({parsed.path.strip('/')})"
        elif "app.close.com" in parsed.netloc:
            label = "Open in Close"
        elif "linkedin.com" in parsed.netloc:
            label = "LinkedIn Profile"
        elif len(url) > 54:
            label = url[:48] + "..."
        parts.append(
            f'<a class="ext" href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(label)}</a>'
            + html.escape(trailing)
        )
        last = end
    parts.append(html.escape(raw[last:]))
    return "".join(parts)


def _verdict_class(verdict):
    v = str(verdict or "").lower()
    if any(w in v for w in ("disqualify", "high risk", "poor", "no fit", "red")):
        return "v-red"
    if any(w in v for w in ("strong", "high fit", "green", "ready")):
        return "v-green"
    return "v-amber"


def brief_html(b):
    """Render an interactive Call Cockpit HTML page (backward-compatible with simple brief JSON)."""
    title = str(b.get("title") or b.get("lead_name") or "Call Cockpit")
    subtitle = str(b.get("subtitle") or b.get("call_time") or "")
    starts_at = str(b.get("starts_at") or "")
    verdict = str(b.get("verdict") or "")
    verdict_note = str(b.get("verdict_note") or "")
    focus_rule = str(b.get("focus_rule") or "")
    opener = str(b.get("opener") or "")
    close_url = _safe_url(b.get("close_url"))
    linkedin_url = _safe_url(b.get("linkedin_url"))
    phone = str(b.get("phone") or "")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "brief"

    # Collect meeting links
    meeting_links = []
    if _safe_url(b.get("meeting_url")):
        meeting_links.append({"label": "Join Call", "url": _safe_url(b["meeting_url"])})
    for ml in b.get("meeting_links") or []:
        if isinstance(ml, dict) and _safe_url(ml.get("url")):
            meeting_links.append({"label": str(ml.get("label") or ml.get("source") or "Join Call"), "url": _safe_url(ml["url"])})
        elif isinstance(ml, str) and _safe_url(ml):
            meeting_links.append({"label": "Join Call", "url": _safe_url(ml)})

    # Collect alerts/warnings (also auto-promote WATCH: items from legacy briefs)
    alerts = [str(a) for a in (b.get("alerts") or b.get("warnings") or []) if a]

    # Action bar buttons
    action_btns = []
    for idx, ml in enumerate(meeting_links):
        lbl = ml["label"] if len(meeting_links) == 1 else f"Join #{idx + 1} ({ml['label']})"
        cls = "btn btn-primary" if idx == 0 else "btn btn-warn"
        action_btns.append(
            f'<a class="{cls}" href="{html.escape(ml["url"], quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(lbl)}</a>'
        )
    if close_url:
        action_btns.append(
            f'<a class="btn" href="{html.escape(close_url, quote=True)}" target="_blank" rel="noopener noreferrer">Open Close</a>'
        )
    if linkedin_url:
        action_btns.append(
            f'<a class="btn" href="{html.escape(linkedin_url, quote=True)}" target="_blank" rel="noopener noreferrer">LinkedIn</a>'
        )
    if phone:
        action_btns.append(
            f'<button type="button" class="btn" data-copy="{html.escape(phone, quote=True)}" onclick="copyText(this)">Phone: {html.escape(phone)}</button>'
        )

    # Meta pill strip
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
    meta_html = ""
    if meta:
        pills = "".join(
            f'<div class="pill"><span class="pill-k">{html.escape(str(k))}</span><span class="pill-v">{_linkify(v)}</span></div>'
            for k, v in meta.items()
            if v not in (None, "")
        )
        if pills:
            meta_html = f'<div class="meta-strip">{pills}</div>'

    # Questions (live interactive checkboxes + inline notes)
    questions = []
    for q in b.get("questions") or []:
        if isinstance(q, dict):
            questions.append((str(q.get("q") or q.get("question") or ""), str(q.get("why") or "")))
        else:
            questions.append((str(q), ""))

    # Legacy sections fallback (auto-separates WATCH warnings, questions vs facts)
    known_keys = {
        "title", "lead_name", "subtitle", "call_time", "starts_at", "verdict", "verdict_note",
        "focus_rule", "opener", "close_url", "linkedin_url", "phone", "meeting_url", "meeting_links",
        "alerts", "warnings", "meta", "xray", "questions", "branches", "offer", "roi",
        "objections", "resources", "brain_tips",
    }
    legacy_cards = []
    for k, v in b.items():
        if k in known_keys:
            continue
        items = v if isinstance(v, list) else [v]
        kl = str(k).lower()
        if "question" in kl or "checklist" in kl:
            for item in items:
                questions.append((str(item), ""))
            continue
        clean_items = []
        for item in items:
            s = str(item)
            if s.upper().startswith("WATCH:"):
                alerts.append(s[6:].strip())
            else:
                clean_items.append(s)
        if clean_items:
            lis = "".join(f"<li>{_linkify(x)}</li>" for x in clean_items)
            legacy_cards.append(f'<section class="card"><h2>{html.escape(str(k))}</h2><ul class="facts">{lis}</ul></section>')

    # Alerts banner HTML
    alerts_html = ""
    if alerts:
        alis = "".join(f"<li>{_linkify(a)}</li>" for a in alerts)
        alerts_html = f'<section class="alert-banner"><div class="alert-title">CALL ALERTS</div><ul>{alis}</ul></section>'

    # Focus rule & peer opener
    focus_html = ""
    if focus_rule or opener:
        parts = []
        if focus_rule:
            parts.append(f'<div class="focus-line"><span class="tag">15s FOCUS</span> {_linkify(focus_rule)}</div>')
        if opener:
            parts.append(
                f'<div class="opener-box"><span class="tag">PEER OPENER</span> '
                f'<span class="opener-text">"{html.escape(opener)}"</span> '
                f'<button type="button" class="mini-btn" data-copy="{html.escape(opener, quote=True)}" onclick="copyText(this)">Copy</button></div>'
            )
        focus_html = f'<section class="card focus-card">{"".join(parts)}</section>'

    # Buyer X-Ray
    xray = b.get("xray") if isinstance(b.get("xray"), dict) else {}
    xray_html = ""
    if xray:
        xparts = []
        if xray.get("stated_vs_real"):
            xparts.append(f'<div class="tension"><strong>Hidden Tension:</strong> {_linkify(xray["stated_vs_real"])}</div>')
        if xray.get("buyer_style"):
            xparts.append(f'<div class="style-note"><strong>Buyer Style:</strong> {_linkify(xray["buyer_style"])}</div>')
        if xray.get("facts"):
            flis = "".join(f"<li>{_linkify(f)}</li>" for f in xray["facts"])
            xparts.append(f'<ul class="facts">{flis}</ul>')
        xray_html = f'<section class="card"><h2>Buyer X-Ray</h2>{"".join(xparts)}</section>'

    # Questions HTML (ONLY checkboxes on the page, persisted in localStorage)
    questions_html = ""
    if questions:
        qrows = []
        for idx, (qtext, qwhy) in enumerate(questions):
            why_html = f'<div class="q-why">{_linkify(qwhy)}</div>' if qwhy else ""
            qrows.append(
                f'<div class="q-row">'
                f'<label class="q-check"><input type="checkbox" data-q="{idx}" onchange="saveState()">'
                f'<span>{_linkify(qtext)}</span></label>{why_html}'
                f'<input type="text" class="q-note" data-note="{idx}" placeholder="Quick note..." oninput="saveState()">'
                f"</div>"
            )
        questions_html = f'<section class="card"><h2>Live Discovery &amp; Fit Gate</h2>{"".join(qrows)}</section>'

    # 3-Branch Call Map
    branches = b.get("branches") or []
    branches_html = ""
    if branches:
        bdivs = []
        for br in branches:
            if not isinstance(br, dict):
                continue
            kind = str(br.get("kind") or "pitch").lower()
            bcls = "br-green" if "pitch" in kind else ("br-red" if "disqual" in kind else "br-blue")
            lbl = str(br.get("label") or kind.upper())
            cond = str(br.get("if") or "")
            act = str(br.get("then") or "")
            bdivs.append(
                f'<div class="branch {bcls}"><div class="br-lbl">{html.escape(lbl)}</div>'
                f'<div class="br-if"><strong>If:</strong> {_linkify(cond)}</div>'
                f'<div class="br-then"><strong>Then:</strong> {_linkify(act)}</div></div>'
            )
        if bdivs:
            branches_html = f'<section class="card"><h2>3-Branch Call Map</h2><div class="branches">{"".join(bdivs)}</div></section>'

    # Offer Thesis + Interactive ROI Calculator
    offer = b.get("offer") if isinstance(b.get("offer"), dict) else {}
    roi = b.get("roi") if isinstance(b.get("roi"), dict) else {}
    offer_html = ""
    if offer or roi:
        cur_c = int(roi.get("current_comp") or 180000)
        tgt_c = int(roi.get("target_comp") or 260000)
        price = int(roi.get("price") or 30000)
        oparts = []
        if offer.get("recommended"):
            oparts.append(f'<div class="offer-rec"><strong>Recommended:</strong> {_linkify(offer["recommended"])}</div>')
        if offer.get("downsell"):
            oparts.append(f'<div class="offer-sub"><strong>Downsell:</strong> {_linkify(offer["downsell"])}</div>')
        if offer.get("disqualify"):
            oparts.append(f'<div class="offer-dq"><strong>Disqualify if:</strong> {_linkify(offer["disqualify"])}</div>')
        oparts.append(
            '<div class="roi-box"><div class="roi-title">LIVE ROI PAYBACK CALCULATOR</div>'
            '<div class="roi-grid">'
            f'<label>Current Comp ($)<input id="roi-cur" type="number" step="5000" value="{cur_c}" oninput="calcROI()"></label>'
            f'<label>Target Comp ($)<input id="roi-tgt" type="number" step="5000" value="{tgt_c}" oninput="calcROI()"></label>'
            f'<label>Program Price ($)<input id="roi-prc" type="number" step="500" value="{price}" oninput="calcROI()"></label>'
            '</div><div id="roi-out" class="roi-out"></div></div>'
        )
        offer_html = f'<section class="card"><h2>Offer Thesis &amp; ROI Math</h2>{"".join(oparts)}</section>'

    # One-Click Objection Switcher
    objections = b.get("objections") or []
    obj_html = ""
    if objections:
        tabs = []
        panels = []
        for idx, ob in enumerate(objections):
            if not isinstance(ob, dict):
                continue
            lbl = str(ob.get("label") or f"Objection {idx + 1}")
            reb = str(ob.get("rebuttal") or "")
            proof = str(ob.get("proof") or "")
            act = " active" if idx == 0 else ""
            tabs.append(f'<button type="button" class="tab{act}" onclick="showObj({idx}, this)">{html.escape(lbl)}</button>')
            copy_payload = f"{reb} {proof}".strip()
            proof_html = f'<div class="obj-proof"><strong>Proof:</strong> {_linkify(proof)}</div>' if proof else ""
            panels.append(
                f'<div class="obj-panel{act}" id="obj-{idx}">'
                f'<div class="obj-reb">{_linkify(reb)}</div>{proof_html}'
                f'<button type="button" class="mini-btn" data-copy="{html.escape(copy_payload, quote=True)}" onclick="copyText(this)">Copy for Zoom Chat</button>'
                f"</div>"
            )
        if tabs:
            obj_html = (
                f'<section class="card"><h2>Live Objection Switcher</h2>'
                f'<div class="tabs">{"".join(tabs)}</div>{"".join(panels)}</section>'
            )

    # Matched Proof / Resources
    resources = b.get("resources") or []
    res_html = ""
    if resources:
        ritems = []
        for r in resources:
            if isinstance(r, dict):
                rtitle = str(r.get("title") or r.get("url") or "Resource")
                rurl = _safe_url(r.get("url"))
                rwhy = str(r.get("why") or "")
                link_part = (
                    f'<a class="ext" href="{html.escape(rurl, quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(rtitle)}</a>'
                    if rurl else html.escape(rtitle)
                )
                copy_btn = (
                    f' <button type="button" class="mini-btn" data-copy="{html.escape(rurl, quote=True)}" onclick="copyText(this)">Copy URL</button>'
                    if rurl else ""
                )
                ritems.append(f'<li>{link_part}{copy_btn}{(" — " + html.escape(rwhy)) if rwhy else ""}</li>')
            else:
                ritems.append(f"<li>{_linkify(r)}</li>")
        res_html = f'<section class="card"><h2>Matched Proof &amp; Links</h2><ul class="facts">{"".join(ritems)}</ul></section>'

    # Win Brain Insights
    brain_tips = b.get("brain_tips") or []
    brain_html = ""
    if brain_tips:
        blis = "".join(f"<li>{_linkify(t)}</li>" for t in brain_tips)
        brain_html = f'<section class="card brain-card"><h2>Win Brain (From Past Calls)</h2><ul class="facts">{blis}</ul></section>'

    left_col = "".join([xray_html, questions_html, branches_html] + legacy_cards)
    right_col = "".join([offer_html, obj_html, res_html, brain_html])
    has_right = bool(right_col.strip())
    grid_html = (
        f'<div class="grid"><div class="col">{left_col}</div><div class="col">{right_col}</div></div>'
        if has_right
        else f'<div class="single">{left_col}</div>'
    )

    verdict_badge = ""
    if verdict:
        vtitle = f' title="{html.escape(verdict_note, quote=True)}"' if verdict_note else ""
        verdict_badge = f'<span class="verdict {_verdict_class(verdict)}"{vtitle}>{html.escape(verdict)}</span>'

    countdown_html = f'<span id="countdown" class="countdown" data-starts="{html.escape(starts_at, quote=True)}"></span>' if starts_at else ""
    subtitle_html = f'<div class="sub">{html.escape(subtitle)} {countdown_html}</div>' if (subtitle or countdown_html) else ""

    # Finish Call Bar (always available for rapid post-call handoff)
    finish_bar = (
        '<section class="card finish-card"><h2>Finish Call — Copy Notes for Recap</h2>'
        '<div class="outcomes">'
        '<button type="button" class="out-btn" onclick="setOutcome(\'Won\', this)">Won</button>'
        '<button type="button" class="out-btn" onclick="setOutcome(\'Follow-up\', this)">Follow-up</button>'
        '<button type="button" class="out-btn" onclick="setOutcome(\'No-Show\', this)">No-Show</button>'
        '<button type="button" class="out-btn" onclick="setOutcome(\'Disqualified\', this)">Disqualified</button>'
        '</div>'
        '<textarea id="buyer-quote" rows="2" placeholder="Exact buyer quote or key takeaway..." oninput="saveState()"></textarea>'
        '<div class="finish-actions">'
        '<button type="button" class="btn btn-primary" onclick="copySummary(this)">Copy Call Summary</button>'
        '<span id="save-hint" class="muted">Notes auto-save locally</span>'
        '</div></section>'
    )

    js = f"""
const STORE_KEY = "closer_cockpit_{slug}";
let selectedOutcome = "";
{_COPY_HELPER_JS}
function copyText(btn) {{
  const text = btn.getAttribute("data-copy") || "";
  if (!text) return;
  _doCopy(text, btn, "Copied!");
}}
function showObj(idx, btn) {{
  document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
  document.querySelectorAll(".obj-panel").forEach(p => p.classList.remove("active"));
  btn.classList.add("active");
  const p = document.getElementById("obj-" + idx);
  if (p) p.classList.add("active");
}}
function calcROI() {{
  const cur = Number(document.getElementById("roi-cur")?.value || 0);
  const tgt = Number(document.getElementById("roi-tgt")?.value || 0);
  const prc = Number(document.getElementById("roi-prc")?.value || 0);
  const out = document.getElementById("roi-out");
  if (!out) return;
  const lift = tgt - cur;
  if (lift <= 0) {{
    out.textContent = "No comp lift entered — verify target comp before pitching.";
    return;
  }}
  const months = prc > 0 ? ((prc / lift) * 12).toFixed(1) : "0.0";
  const netYr1 = lift - prc;
  out.innerHTML = `<strong>+$${{lift.toLocaleString()}}/yr lift</strong> · Payback in <strong>${{months}} mo</strong> · Yr 1 net: <strong>$${{netYr1.toLocaleString()}}</strong>`;
}}
function setOutcome(val, btn) {{
  selectedOutcome = val;
  document.querySelectorAll(".out-btn").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  saveState();
}}
function saveState() {{
  const checks = {{}};
  document.querySelectorAll("input[data-q]").forEach(el => checks[el.dataset.q] = el.checked);
  const notes = {{}};
  document.querySelectorAll("input[data-note]").forEach(el => notes[el.dataset.note] = el.value);
  const quote = document.getElementById("buyer-quote")?.value || "";
  try {{
    localStorage.setItem(STORE_KEY, JSON.stringify({{checks, notes, outcome: selectedOutcome, quote}}));
  }} catch (e) {{}}
}}
function loadState() {{
  try {{
    const saved = JSON.parse(localStorage.getItem(STORE_KEY) || "{{}}");
    if (saved.checks) document.querySelectorAll("input[data-q]").forEach(el => el.checked = !!saved.checks[el.dataset.q]);
    if (saved.notes) document.querySelectorAll("input[data-note]").forEach(el => el.value = saved.notes[el.dataset.note] || "");
    if (saved.quote && document.getElementById("buyer-quote")) document.getElementById("buyer-quote").value = saved.quote;
    if (saved.outcome) {{
      selectedOutcome = saved.outcome;
      document.querySelectorAll(".out-btn").forEach(b => {{ if (b.textContent === saved.outcome) b.classList.add("active"); }});
    }}
  }} catch (e) {{}}
}}
function copySummary(btn) {{
  const lines = ["# Call Summary: " + document.title];
  if (selectedOutcome) lines.push("Outcome: " + selectedOutcome);
  const quote = document.getElementById("buyer-quote")?.value.trim();
  if (quote) lines.push("Buyer Quote: \\"" + quote + "\\"");
  lines.push("\\n## Discovery Notes");
  document.querySelectorAll(".q-row").forEach(row => {{
    const cb = row.querySelector("input[data-q]");
    const q = row.querySelector(".q-check span")?.textContent || "";
    const n = row.querySelector("input[data-note]")?.value.trim() || "";
    if (cb?.checked || n) lines.push(`- [${{cb?.checked ? "x" : " "}}] ${{q}}${{n ? " -> " + n : ""}}`);
  }});
  _doCopy(lines.join("\\n"), btn, "Summary Copied!");
}}
function tickCountdown() {{
  const el = document.getElementById("countdown");
  if (!el) return;
  const target = Date.parse(el.dataset.starts || "");
  if (isNaN(target)) return;
  const diff = Math.floor((target - Date.now()) / 1000);
  if (diff > 0) {{
    const h = Math.floor(diff / 3600), m = Math.floor((diff % 3600) / 60), s = diff % 60;
    el.textContent = (h > 0 ? h + "h " : "") + m + "m " + s + "s";
    el.className = "countdown " + (diff <= 600 ? "cd-soon" : "cd-wait");
  }} else if (diff > -3600) {{
    el.textContent = "LIVE NOW";
    el.className = "countdown cd-live";
  }} else {{
    el.textContent = "ENDED";
    el.className = "countdown cd-ended";
  }}
}}
loadState();
calcROI();
tickCountdown();
setInterval(tickCountdown, 1000);
"""

    css = (
        ":root{--bg:#0b0e14;--card:#141923;--card2:#1a2130;--line:#252d3d;--fg:#e8ecf4;--muted:#94a3b8;"
        "--accent:#5eead4;--blue:#60a5fa;--amber:#fbbf24;--red:#f87171;--green:#34d399}"
        "*{box-sizing:border-box}"
        "body{font:15px/1.5 system-ui,-apple-system,sans-serif;max-width:1180px;margin:0 auto;padding:1.2rem 1.2rem 3rem;background:var(--bg);color:var(--fg)}"
        ".topbar{position:sticky;top:0;z-index:10;background:rgba(11,14,20,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);"
        "padding:.85rem 0;margin-bottom:1rem;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:.8rem}"
        ".title-wrap{display:flex;flex-direction:column;gap:.2rem}"
        ".title-row{display:flex;align-items:center;gap:.65rem;flex-wrap:wrap}"
        "h1{color:var(--accent);margin:0;font-size:1.55rem}h2{color:var(--blue);margin:0 0 .7rem;font-size:.9rem;text-transform:uppercase;letter-spacing:.06em}"
        ".sub{color:var(--muted);font-size:.92rem;display:flex;align-items:center;gap:.55rem;flex-wrap:wrap}"
        ".actions{display:flex;flex-wrap:wrap;gap:.45rem}"
        ".btn{display:inline-flex;align-items:center;padding:.45rem .8rem;border-radius:8px;border:1px solid var(--line);background:var(--card2);"
        "color:var(--fg);text-decoration:none;font:600 .86rem/1.2 inherit;cursor:pointer}"
        ".btn:hover{border-color:var(--accent)}.btn-primary{background:var(--accent);color:#0b0e14;border-color:var(--accent)}"
        ".btn-warn{background:#2d2009;color:var(--amber);border-color:#78530b}"
        ".mini-btn{padding:.22rem .55rem;border-radius:6px;border:1px solid var(--line);background:var(--card2);color:var(--accent);font:600 .78rem inherit;cursor:pointer}"
        ".verdict{padding:.24rem .65rem;border-radius:999px;font-size:.78rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase}"
        ".v-green{background:#0d2e22;color:var(--green);border:1px solid #166534}"
        ".v-amber{background:#2d2009;color:var(--amber);border:1px solid #854d0e}"
        ".v-red{background:#311217;color:var(--red);border:1px solid #991b1b}"
        ".countdown{padding:.12rem .5rem;border-radius:6px;font-size:.78rem;font-weight:700}"
        ".cd-wait{background:#172033;color:var(--blue)}.cd-soon{background:#2d2009;color:var(--amber)}.cd-live{background:#0d2e22;color:var(--green)}.cd-ended{background:#1e2430;color:var(--muted)}"
        ".alert-banner{background:#2a1115;border:1px solid var(--red);border-left:4px solid var(--red);border-radius:10px;padding:.8rem 1rem;margin-bottom:1rem}"
        ".alert-title{color:var(--red);font-weight:800;font-size:.82rem;letter-spacing:.06em;margin-bottom:.3rem}"
        ".alert-banner ul{margin:0;padding-left:1.15rem;color:#fecaca}.alert-banner li{margin:.25rem 0}"
        ".meta-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.6rem;margin-bottom:1rem}"
        ".pill{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:.55rem .8rem}"
        ".pill-k{display:block;font-size:.72rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}"
        ".pill-v{font-weight:600;font-size:.94rem;color:var(--fg)}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.15rem;margin-bottom:1rem}"
        ".focus-card{border-color:#1f4b47;background:linear-gradient(180deg,#112026,#141923)}"
        ".focus-line{font-size:1rem;font-weight:600;margin-bottom:.45rem}.opener-box{color:#cbd5e1;font-size:.93rem}"
        ".tag{display:inline-block;padding:.1rem .42rem;border-radius:5px;background:#1a2e35;color:var(--accent);font-size:.72rem;font-weight:700;margin-right:.35rem}"
        ".grid{display:grid;grid-template-columns:1.15fr .85fr;gap:1rem;align-items:start}"
        "@media(max-width:860px){.grid{grid-template-columns:1fr}}"
        "a.ext{color:var(--accent);text-decoration:underline;text-underline-offset:2px}"
        ".facts{margin:0;padding-left:1.15rem}.facts li{margin:.4rem 0}"
        ".tension{background:#231b12;border-left:3px solid var(--amber);padding:.55rem .75rem;border-radius:6px;margin-bottom:.6rem}"
        ".style-note{color:#cbd5e1;margin-bottom:.6rem;font-size:.92rem}"
        ".q-row{border-bottom:1px solid #1e2636;padding:.55rem 0}.q-row:last-child{border-bottom:0}"
        ".q-check{display:flex;gap:.55rem;align-items:flex-start;cursor:pointer;font-weight:500}"
        ".q-check input{margin-top:.25rem;accent-color:var(--accent)}"
        ".q-check input:checked+span{text-decoration:line-through;opacity:.55}"
        ".q-why{color:var(--muted);font-size:.82rem;margin:.18rem 0 0 1.45rem}"
        ".q-note{width:calc(100% - 1.45rem);margin:.35rem 0 0 1.45rem;padding:.35rem .55rem;border-radius:6px;border:1px solid var(--line);background:#0f141e;color:var(--fg);font:inherit;font-size:.86rem}"
        ".branches{display:grid;gap:.6rem}.branch{padding:.65rem .8rem;border-radius:8px;border:1px solid var(--line)}"
        ".br-green{background:#0d221c;border-left:4px solid var(--green)}.br-blue{background:#111d30;border-left:4px solid var(--blue)}.br-red{background:#261217;border-left:4px solid var(--red)}"
        ".br-lbl{font-weight:800;font-size:.78rem;letter-spacing:.05em;margin-bottom:.2rem}.br-if,.br-then{font-size:.89rem}"
        ".offer-rec{font-size:.96rem;margin-bottom:.35rem}.offer-sub,.offer-dq{font-size:.88rem;color:#cbd5e1;margin-bottom:.3rem}"
        ".roi-box{margin-top:.75rem;padding:.75rem;border-radius:8px;background:#0f141e;border:1px solid var(--line)}"
        ".roi-title{font-size:.75rem;font-weight:700;color:var(--accent);letter-spacing:.05em;margin-bottom:.5rem}"
        ".roi-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:.5rem}"
        ".roi-grid label{font-size:.75rem;color:var(--muted);display:flex;flex-direction:column;gap:.2rem}"
        ".roi-grid input{padding:.38rem .45rem;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:600 .88rem inherit;width:100%}"
        ".roi-out{margin-top:.55rem;font-size:.92rem;color:var(--green)}"
        ".tabs{display:flex;flex-wrap:wrap;gap:.4rem;margin-bottom:.7rem}"
        ".tab{padding:.32rem .68rem;border-radius:999px;border:1px solid var(--line);background:var(--card2);color:var(--muted);font:600 .82rem inherit;cursor:pointer}"
        ".tab.active{background:var(--accent);color:#0b0e14;border-color:var(--accent)}"
        ".obj-panel{display:none}.obj-panel.active{display:block}"
        ".obj-reb{margin-bottom:.5rem;font-size:.94rem}.obj-proof{font-size:.86rem;color:#cbd5e1;margin-bottom:.55rem}"
        ".brain-card{border-color:#293b5f}"
        ".outcomes{display:flex;flex-wrap:wrap;gap:.45rem;margin-bottom:.65rem}"
        ".out-btn{padding:.35rem .75rem;border-radius:8px;border:1px solid var(--line);background:var(--card2);color:var(--fg);font:600 .85rem inherit;cursor:pointer}"
        ".out-btn.active{background:var(--blue);color:#0b0e14;border-color:var(--blue)}"
        "textarea{width:100%;padding:.55rem .7rem;border-radius:8px;border:1px solid var(--line);background:#0f141e;color:var(--fg);font:inherit;margin-bottom:.65rem}"
        ".finish-actions{display:flex;align-items:center;gap:.8rem}.muted{color:var(--muted);font-size:.84rem}"
    )

    return (
        f"<!doctype html><!-- closer-cockpit-v2 --><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><style>{css}</style>"
        f'<header class="topbar"><div class="title-wrap">'
        f'<div class="title-row"><h1>{html.escape(title)}</h1>{verdict_badge}</div>{subtitle_html}'
        f'</div><div class="actions">{"".join(action_btns)}</div></header>'
        f"{alerts_html}{meta_html}{focus_html}{grid_html}{finish_bar}"
        f"<script>{js}</script>"
    )


def battleplan_html(plan):
    """Render a Morning Battleplan HTML page ranking today's calls by EV plus stale deals."""
    rep = str(plan.get("rep") or "Rep")
    date_label = str(plan.get("date") or time.strftime("%A, %b %d"))
    calls = plan.get("calls") or []
    stale = plan.get("stale_deals") or []
    reminders = plan.get("reminders") or []
    total_ev = sum(int(c.get("ev") or 0) for c in calls)

    call_rows = []
    for c in calls:
        fit = str(c.get("verdict") or "VERIFY FIT")
        ev = int(c.get("ev") or 0)
        brief_path = str(c.get("brief_html") or "")
        brief_href = _safe_url(_file_uri(brief_path) if brief_path and "://" not in brief_path else brief_path, allow_file=True)
        btns = []
        if brief_href:
            btns.append(f'<a class="btn btn-primary" href="{html.escape(brief_href, quote=True)}">Open Cockpit</a>')
        m_url = _safe_url(c.get("meeting_url"))
        if m_url:
            btns.append(f'<a class="btn" href="{html.escape(m_url, quote=True)}" target="_blank" rel="noopener noreferrer">Join</a>')
        c_url = _safe_url(c.get("close_url"))
        if c_url:
            btns.append(f'<a class="btn" href="{html.escape(c_url, quote=True)}" target="_blank" rel="noopener noreferrer">Close</a>')
        call_rows.append(
            f'<div class="row"><div class="row-main">'
            f'<div class="row-top"><span class="time">{html.escape(str(c.get("time") or ""))}</span>'
            f'<strong>{html.escape(str(c.get("lead_name") or "Lead"))}</strong>'
            f'<span class="verdict {_verdict_class(fit)}">{html.escape(fit)}</span>'
            f'<span class="ev">${ev:,} EV</span></div>'
            f'<div class="row-sub">{html.escape(str(c.get("tier") or ""))} · {_linkify(c.get("focus_rule") or "")}</div>'
            f'</div><div class="row-btns">{"".join(btns)}</div></div>'
        )
    calls_body = "".join(call_rows) or '<p class="muted">No calls scheduled in this window.</p>'

    stale_cards = []
    for s in stale:
        bump = str(s.get("bump") or "")
        s_btns = []
        if bump:
            s_btns.append(f'<button type="button" class="mini-btn" data-copy="{html.escape(bump, quote=True)}" onclick="copyText(this)">Copy Bump</button>')
        s_close_url = _safe_url(s.get("close_url"))
        if s_close_url:
            s_btns.append(f'<a class="mini-btn" href="{html.escape(s_close_url, quote=True)}" target="_blank" rel="noopener noreferrer">Open Close</a>')
        stale_cards.append(
            f'<div class="stale-card"><div class="stale-top"><strong>{html.escape(str(s.get("lead_name") or ""))}</strong>'
            f'<span class="muted">{html.escape(str(s.get("hours_stale") or ""))}h silent · {html.escape(str(s.get("value") or ""))}</span></div>'
            f'<div class="bump">{html.escape(bump)}</div><div class="row-btns">{"".join(s_btns)}</div></div>'
        )
    stale_body = "".join(stale_cards) or '<p class="muted">No stale deals needing a bump.</p>'

    rem_lis = "".join(f'<li>{html.escape(str(r))}</li>' for r in reminders)
    rem_section = f'<section class="card"><h2>Scheduled Timers</h2><ul>{rem_lis}</ul></section>' if rem_lis else ""

    css = (
        ":root{--bg:#0b0e14;--card:#141923;--card2:#1a2130;--line:#252d3d;--fg:#e8ecf4;--muted:#94a3b8;"
        "--accent:#5eead4;--blue:#60a5fa;--amber:#fbbf24;--red:#f87171;--green:#34d399}"
        "body{font:15px/1.5 system-ui,-apple-system,sans-serif;max-width:980px;margin:2rem auto;padding:0 1.2rem;background:var(--bg);color:var(--fg)}"
        "h1{color:var(--accent);margin:0 0 .3rem;font-size:1.7rem}h2{color:var(--blue);margin:0 0 .75rem;font-size:.9rem;text-transform:uppercase;letter-spacing:.06em}"
        ".stats{display:flex;gap:.75rem;flex-wrap:wrap;margin:1rem 0 1.2rem}"
        ".stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:.6rem 1rem}"
        ".stat b{display:block;font-size:1.2rem;color:var(--accent)}.stat span{font-size:.78rem;color:var(--muted)}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.2rem;margin-bottom:1rem}"
        ".row{display:flex;justify-content:space-between;align-items:center;gap:1rem;padding:.75rem 0;border-bottom:1px solid #1e2636;flex-wrap:wrap}"
        ".row:last-child{border-bottom:0}.row-top{display:flex;align-items:center;gap:.55rem;flex-wrap:wrap}"
        ".time{color:var(--amber);font-weight:700}.ev{color:var(--green);font-weight:700;font-size:.88rem}"
        ".row-sub{color:#cbd5e1;font-size:.88rem;margin-top:.2rem}.row-btns{display:flex;gap:.4rem;flex-wrap:wrap}"
        ".btn{display:inline-flex;padding:.4rem .75rem;border-radius:8px;border:1px solid var(--line);background:var(--card2);color:var(--fg);text-decoration:none;font:600 .84rem inherit}"
        ".btn-primary{background:var(--accent);color:#0b0e14;border-color:var(--accent)}"
        ".mini-btn{padding:.25rem .6rem;border-radius:6px;border:1px solid var(--line);background:var(--card2);color:var(--accent);text-decoration:none;font:600 .8rem inherit;cursor:pointer}"
        ".verdict{padding:.16rem .55rem;border-radius:999px;font-size:.72rem;font-weight:700;text-transform:uppercase}"
        ".v-green{background:#0d2e22;color:var(--green)}.v-amber{background:#2d2009;color:var(--amber)}.v-red{background:#311217;color:var(--red)}"
        ".stale-card{padding:.7rem .85rem;border-radius:8px;background:#0f141e;border:1px solid var(--line);margin-bottom:.6rem}"
        ".stale-top{display:flex;justify-content:space-between;gap:.5rem;margin-bottom:.3rem}.bump{color:#cbd5e1;font-size:.9rem;margin-bottom:.45rem}"
        ".muted{color:var(--muted)}"
    )
    js = _COPY_HELPER_JS + "function copyText(b){const t=b.dataset.copy||'';if(t)_doCopy(t,b,'Copied!');}"
    return (
        f"<!doctype html><meta charset=utf-8><title>Battleplan — {html.escape(rep)}</title><style>{css}</style>"
        f"<h1>Morning Battleplan — {html.escape(rep)}</h1><div class=muted>{html.escape(date_label)}</div>"
        f'<div class="stats">'
        f'<div class="stat"><b>{len(calls)}</b><span>Calls Today</span></div>'
        f'<div class="stat"><b>${total_ev:,}</b><span>Total Expected Value</span></div>'
        f'<div class="stat"><b>{len(stale)}</b><span>Stale Deals (&gt;48h)</span></div>'
        f"</div>"
        f'<section class="card"><h2>Today\'s Calls (Ranked)</h2>{calls_body}</section>'
        f'<section class="card"><h2>Stale Deals Needing a 2-Line Bump</h2>{stale_body}</section>'
        f"{rem_section}<script>{js}</script>"
    )


def build_postcall_package(transcript_path, lead_name, tier="", outcome="follow_up", proof_url="", next_step="15-minute follow-up call"):
    """Extract verbatim buyer quotes and generate ready-to-approve recap email, SMS, and Close note."""
    with open(transcript_path, encoding="utf-8") as f:
        raw = f.read()
    lines = []
    if transcript_path.endswith(".json"):
        data = json.loads(raw)
        if isinstance(data, list):
            turns = data
        elif isinstance(data, dict):
            turns = data.get("transcript") or data.get("turns") or data.get("utterances") or data.get("messages") or []
        else:
            turns = []
        if isinstance(turns, str):
            for ln in turns.splitlines():
                ln = ln.strip()
                if ":" in ln:
                    sp, txt = ln.split(":", 1)
                    lines.append((sp.strip().lower(), txt.strip()))
                elif ln:
                    lines.append(("unknown", ln))
        elif isinstance(turns, list):
            for t in turns:
                if not isinstance(t, dict):
                    continue
                spk_raw = t.get("speaker") or t.get("role") or t.get("name") or ""
                if isinstance(spk_raw, dict):
                    spk_raw = spk_raw.get("display_name") or spk_raw.get("name") or ""
                speaker = str(spk_raw).strip().lower()
                text = str(t.get("text") or t.get("content") or "").strip()
                if text:
                    lines.append((speaker, text))
    else:
        for ln in raw.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            if ":" in ln:
                sp, txt = ln.split(":", 1)
                lines.append((sp.strip().lower(), txt.strip()))
            else:
                lines.append(("unknown", ln))

    buyer_lines = [txt for sp, txt in lines if sp in ("prospect", "buyer", "lead", "client") or (sp not in ("rep", "seller", "agent", "host") and len(txt) > 25)]
    rep_text = " ".join(txt for sp, txt in lines if sp in ("rep", "seller", "agent", "host")).lower()

    # Extract high-signal buyer quotes (pain, timeline, comp, objections)
    signal_words = ("salary", "comp", "$", "month", "week", "stuck", "interview", "offer", "visa", "spouse", "wife", "husband", "time", "culture", "budget", "director", "role")
    scored = []
    for bl in buyer_lines:
        score = sum(1 for w in signal_words if w in bl.lower())
        if score > 0 and 20 <= len(bl) <= 220:
            scored.append((score, bl))
    scored.sort(key=lambda x: x[0], reverse=True)
    quotes = [q for _, q in scored[:3]] or buyer_lines[:2]

    # Detect missed discovery check
    missed = []
    if not any(w in rep_text for w in ("spouse", "partner", "wife", "husband", "decision")):
        missed.append("Did not check spouse/partner sign-off before discussing price.")
    if not any(w in rep_text for w in ("visa", "citizen", "h1b", "opt", "location")):
        missed.append("Did not verify visa or region eligibility explicitly.")
    if not any(w in rep_text for w in ("hours", "week", "bandwidth")):
        missed.append("Did not confirm weekly hours available.")
    missed_tip = missed[0] if missed else "Covered core qualification checks cleanly."

    quote_line = f'You mentioned: "{quotes[0]}"' if quotes else "Thanks for walking through your current search and target role."
    tier_line = f"Based on your gap, the right fit is {tier}." if tier else "Based on our chat, we mapped the exact track that fits your goals."
    proof_line = f"\nHere is the proof story we discussed: {proof_url}" if proof_url else ""

    first_name = (str(lead_name or "").strip().split() or ["there"])[0]
    recap_email = (
        f"Subject: Next steps — {lead_name}\n\n"
        f"Hi {first_name},\n\n"
        f"Good speaking today. {quote_line}\n\n"
        f"{tier_line}{proof_line}\n\n"
        f"Next step: {next_step}. Reply here if you want to adjust the time.\n\n"
        f"Best,"
    )
    recap_sms = (
        f"Hey {first_name}, just sent the short recap email"
        f"{' + link' if proof_url else ''}. Let me know if {next_step} still works."
    )
    close_note = (
        f"Outcome: {outcome}\n"
        f"Recommended Tier: {tier or 'TBD'}\n"
        f"Buyer Quotes:\n" + ("\n".join(f"- \"{q}\"" for q in quotes) or "- None captured") + "\n"
        f"Coaching Flag: {missed_tip}\n"
        f"Next Step: {next_step}"
    )
    return {
        "lead": lead_name,
        "outcome": outcome,
        "tier": tier,
        "buyer_quotes": quotes,
        "missed_question": missed_tip,
        "recap_email": recap_email,
        "recap_sms": recap_sms,
        "close_note": close_note,
    }


def postcall_html(pkg):
    """Render an interactive Post-Call Action Card with 1-click Copy buttons."""
    lead = html.escape(str(pkg.get("lead") or "Lead"))
    quotes_html = "".join(f'<li>"{html.escape(q)}"</li>' for q in (pkg.get("buyer_quotes") or [])) or "<li>No quotes extracted.</li>"
    def _copy_card(heading, text):
        return (
            f'<section class="card"><div class="head"><h2>{html.escape(heading)}</h2>'
            f'<button type="button" class="btn" data-copy="{html.escape(text, quote=True)}" onclick="copyText(this)">Copy</button></div>'
            f'<pre>{_linkify(text)}</pre></section>'
        )
    css = (
        ":root{--bg:#0b0e14;--card:#141923;--line:#252d3d;--fg:#e8ecf4;--muted:#94a3b8;--accent:#5eead4;--blue:#60a5fa;--amber:#fbbf24}"
        "body{font:15px/1.5 system-ui,-apple-system,sans-serif;max-width:860px;margin:2rem auto;padding:0 1.2rem;background:var(--bg);color:var(--fg)}"
        "h1{color:var(--accent);margin:0 0 .35rem}h2{color:var(--blue);margin:0;font-size:.9rem;text-transform:uppercase;letter-spacing:.06em}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.2rem;margin-bottom:1rem}"
        ".head{display:flex;justify-content:space-between;align-items:center;margin-bottom:.6rem}"
        ".btn{padding:.32rem .75rem;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:#0b0e14;font:700 .82rem inherit;cursor:pointer}"
        "pre{white-space:pre-wrap;font:inherit;margin:0;background:#0f141e;padding:.8rem;border-radius:8px;border:1px solid var(--line)}"
        ".flag{background:#2d2009;border-left:4px solid var(--amber);padding:.65rem .85rem;border-radius:8px;color:#fde68a;margin-bottom:1rem}"
        "a.ext{color:var(--accent)}ul{margin:.4rem 0 0;padding-left:1.2rem}"
    )
    js = _COPY_HELPER_JS + "function copyText(b){const t=b.dataset.copy||'';if(t)_doCopy(t,b,'Copied!');}"
    return (
        f"<!doctype html><meta charset=utf-8><title>Post-Call — {lead}</title><style>{css}</style>"
        f"<h1>Post-Call Package — {lead}</h1>"
        f'<div class="flag"><strong>Coaching Flag:</strong> {html.escape(str(pkg.get("missed_question") or ""))}</div>'
        f'<section class="card"><h2>Verbatim Buyer Quotes</h2><ul>{quotes_html}</ul></section>'
        + _copy_card("Draft Recap Email (Approve Before Sending)", pkg.get("recap_email", ""))
        + _copy_card("Draft Follow-Up SMS", pkg.get("recap_sms", ""))
        + _copy_card("Close CRM Note", pkg.get("close_note", ""))
        + f"<script>{js}</script>"
    )


def _add_llm_flags(p):
    p.add_argument("--url", help="OpenAI-compatible API base URL (default: CLOSER_LLM_URL or Ollama)")
    p.add_argument("--model", help="Model name (default: CLOSER_LLM_MODEL)")
    p.add_argument("--api-key", help="API key (default: CLOSER_LLM_API_KEY or OPENAI_API_KEY)")


def _write_text(path, content):
    expanded = _expand_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(expanded)), exist_ok=True)
    with open(expanded, "w", encoding="utf-8") as f:
        f.write(content)


def _configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv):
    _configure_stdio()
    parser = argparse.ArgumentParser(prog="closer", add_help=True)
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("status")
    p_init = sub.add_parser("init")
    p_init.add_argument("--rep", required=True, help="Rep name")
    p_init.add_argument("--crm", default="none", help="CRM connection mode (none|close_api|close_mcp|set_sails_mcp)")
    p_init.add_argument("--notes", default="", help="Optional rep preferences or notes")

    p_auth = sub.add_parser("auth")
    p_auth.add_argument("--close-key", help="Close CRM API key (stored locally with 0600 permissions)")
    p_auth.add_argument("--stdin", action="store_true", help="Read Close API key from stdin")
    p_auth.add_argument("--no-verify", action="store_true", help="Skip live /me/ verification")

    p_conn = sub.add_parser("connect")
    p_conn.add_argument("--rep", default="", help="Pre-fill rep name")
    p_conn.add_argument("--timeout", type=int, default=300, help="Auto-shutdown timeout in seconds")
    p_conn.add_argument("--detach", action="store_true", help="Return immediately instead of waiting for submit")
    p_conn.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    p_conn.add_argument("--no-verify", action="store_true", help="Skip live /me/ verification")

    p_calls = sub.add_parser("calls")
    p_calls.add_argument("--rep", help="Filter upcoming calls by rep name or email")
    p_calls.add_argument("--hours", type=int, default=24, help="Lookahead window in hours (default: 24)")

    p_stale = sub.add_parser("stale")
    p_stale.add_argument("--rep", help="Filter stale deals by rep name or email")
    p_stale.add_argument("--hours", type=int, default=48, help="Minimum hours untouched (default: 48)")

    p_lead = sub.add_parser("lead")
    p_lead.add_argument("lead_id", help="Close lead ID (e.g. lead_xxx)")

    p_log = sub.add_parser("log")
    p_log.add_argument("--lead", required=True)
    p_log.add_argument("--outcome", required=True, choices=["won", "lost", "disqualified", "no_show", "follow_up"])
    p_log.add_argument("--tier", default="")
    p_log.add_argument("--archetype", default="general")
    p_log.add_argument("--blocker", default="")
    p_log.add_argument("--winning-line", default="")
    p_log.add_argument("--missed-question", default="")
    p_log.add_argument("--lead-id", default="")
    p_log.add_argument("--notes", default="")

    p_brain = sub.add_parser("brain")
    p_brain.add_argument("--archetype", default="")

    p_inst = sub.add_parser("install")
    p_inst.add_argument("--target", default="all")
    p_inst.add_argument("--bin", action="store_true")
    p_inst.add_argument("--uninstall", action="store_true")

    p_rem = sub.add_parser("remind")
    p_rem.add_argument("delay")
    p_rem.add_argument("msg")
    p_rem.add_argument("--open", dest="open_path")

    p_rc = sub.add_parser("remind-call")
    p_rc.add_argument("starts_at", help="ISO timestamp of call start")
    p_rc.add_argument("label", help="Lead name or call label")
    p_rc.add_argument("--open", dest="open_path")
    p_rc.add_argument("--minutes-before", type=int, default=10)

    sub.add_parser("list")
    sub.add_parser("check")
    p_can = sub.add_parser("cancel")
    p_can.add_argument("id")
    p_fire = sub.add_parser("fire")
    p_fire.add_argument("id")

    p_view = sub.add_parser("view")
    p_view.add_argument("path")
    p_brief = sub.add_parser("brief")
    p_brief.add_argument("path")
    p_brief.add_argument("--html", dest="html_out")
    p_brief.add_argument("--open", action="store_true")

    p_bp = sub.add_parser("battleplan")
    p_bp.add_argument("path", help="Path to battleplan JSON")
    p_bp.add_argument("--html", dest="html_out")
    p_bp.add_argument("--open", action="store_true")

    p_pc = sub.add_parser("postcall")
    p_pc.add_argument("transcript", help="Transcript or call notes file (.json/.txt/.md)")
    p_pc.add_argument("--lead", required=True)
    p_pc.add_argument("--tier", default="")
    p_pc.add_argument("--outcome", default="follow_up")
    p_pc.add_argument("--proof-url", default="")
    p_pc.add_argument("--next-step", default="15-minute follow-up call")
    p_pc.add_argument("--archetype", default="general")
    p_pc.add_argument("--save-brain", action="store_true")
    p_pc.add_argument("--html", dest="html_out")
    p_pc.add_argument("--open", action="store_true")

    p_td = sub.add_parser("teardown")
    p_td.add_argument("target", help="Transcript file (.json/.txt/.md) or directory")
    p_td.add_argument("--playbook", default=DEFAULT_PLAYBOOK)
    p_td.add_argument("--html", dest="html_out")
    p_td.add_argument("--json", dest="json_out")
    p_td.add_argument("--open", action="store_true")
    p_td.add_argument("--save-brain", action="store_true")
    _add_llm_flags(p_td)

    p_ex = sub.add_parser("extract-personas")
    p_ex.add_argument("target", help="Transcript file or directory")
    p_ex.add_argument("--out", required=True)
    _add_llm_flags(p_ex)

    p_ar = sub.add_parser("arena")
    p_ar.add_argument("playbooks", nargs="+", help="One or more markdown playbook files")
    p_ar.add_argument("--personas", default=DEFAULT_PERSONAS)
    p_ar.add_argument("--turns", type=int, default=8)
    p_ar.add_argument("--html", dest="html_out")
    p_ar.add_argument("--json", dest="json_out")
    p_ar.add_argument("--open", action="store_true")
    _add_llm_flags(p_ar)

    p_rp = sub.add_parser("roleplay")
    p_rp.add_argument("persona_id", nargs="?")
    p_rp.add_argument("--personas", default=DEFAULT_PERSONAS)
    p_rp.add_argument("--playbook", default=DEFAULT_PLAYBOOK)
    p_rp.add_argument("--turns", type=int, default=10)
    _add_llm_flags(p_rp)

    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        sys.exit(1)

    if args.cmd == "status":
        print(json.dumps(get_status(), indent=2))
    elif args.cmd == "init":
        crm_mode = args.crm
        if crm_mode == "none" and load_close_key():
            crm_mode = "close_api"
        profile = {
            "rep": args.rep,
            "crm": crm_mode,
            "notes": args.notes,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        save_profile(profile)
        print(json.dumps(profile, indent=2))
    elif args.cmd == "connect":
        if args.detach:
            res = launch_connect_form(
                rep=args.rep,
                timeout_sec=args.timeout,
                verify=not args.no_verify,
                open_browser=not args.no_open,
            )
            print(json.dumps(res, indent=2))
        else:
            res = serve_connect_form(
                rep=args.rep,
                timeout_sec=args.timeout,
                verify=not args.no_verify,
                open_browser=not args.no_open,
            )
            print(json.dumps(res, indent=2))
    elif args.cmd == "auth":
        key = sys.stdin.read().strip() if args.stdin else (args.close_key or "").strip()
        if not key:
            print("error: provide --close-key <key> or --stdin", file=sys.stderr)
            sys.exit(1)
        info = {"connected": True, "verified": False}
        if not args.no_verify:
            me = close_get("/me/", api_key=key)
            info["verified"] = True
            info["user"] = f"{me.get('first_name', '')} {me.get('last_name', '')}".strip()
            info["email"] = me.get("email")
        save_close_key(key)
        print(json.dumps(info, indent=2))
    elif args.cmd == "calls":
        rep = args.rep or (load_profile() or {}).get("rep")
        print(json.dumps(fetch_upcoming_calls(rep=rep, hours=args.hours), indent=2))
    elif args.cmd == "stale":
        rep = args.rep or (load_profile() or {}).get("rep")
        print(json.dumps(fetch_stale_deals(rep=rep, stale_hours=args.hours), indent=2))
    elif args.cmd == "lead":
        print(json.dumps(fetch_lead_context(args.lead_id), indent=2))
    elif args.cmd == "log":
        entry = log_call_outcome(
            lead=args.lead,
            outcome=args.outcome,
            tier=args.tier,
            archetype=args.archetype,
            blocker=args.blocker,
            winning_line=args.winning_line,
            missed_question=args.missed_question,
            lead_id=args.lead_id,
            notes=args.notes,
        )
        print(json.dumps(entry, indent=2))
    elif args.cmd == "brain":
        print(json.dumps(query_brain(archetype=args.archetype or None), indent=2))
    elif args.cmd == "remind":
        remind(args.delay, args.msg, args.open_path)
    elif args.cmd == "remind-call":
        res = remind_before_call(args.starts_at, args.label, open_path=args.open_path, minutes_before=args.minutes_before)
        print(json.dumps(res, indent=2))
    elif args.cmd == "list":
        for i in load():
            late = " (OVERDUE)" if i["due"] < time.time() else ""
            print(i["id"], time.strftime("%a %d %b %H:%M", time.localtime(i["due"])), i["msg"], late)
    elif args.cmd == "cancel":
        items = load()
        kept = [i for i in items if i["id"] != args.id]
        save(kept)
        if len(kept) < len(items):
            _cleanup_native(args.id)
            print("cancelled")
        else:
            print("not found")
    elif args.cmd == "fire":
        fire_by_id(args.id)
    elif args.cmd == "check":
        for i in load():
            if i["due"] < time.time():
                fire(i)
    elif args.cmd == "view":
        webbrowser.open(_file_uri(args.path))
    elif args.cmd == "brief":
        with open(_expand_path(args.path), encoding="utf-8") as f:
            data = json.load(f)
        missing = [k for k in ("verdict", "xray", "questions", "branches", "offer", "roi", "objections") if not data.get(k)]
        if missing:
            print(
                f"warning: brief is missing rich cockpit sections ({', '.join(missing)}). "
                "See guides/workflows/prep.md or use lead['cockpit_template'] for the full 2-column cockpit.",
                file=sys.stderr,
            )
        doc = brief_html(data)
        if args.html_out:
            _write_text(args.html_out, doc)
            if args.open:
                webbrowser.open(_file_uri(args.html_out))
        else:
            print(doc)
    elif args.cmd == "battleplan":
        with open(_expand_path(args.path), encoding="utf-8") as f:
            doc = battleplan_html(json.load(f))
        if args.html_out:
            _write_text(args.html_out, doc)
            if args.open:
                webbrowser.open(_file_uri(args.html_out))
        else:
            print(doc)
    elif args.cmd == "postcall":
        pkg = build_postcall_package(
            _expand_path(args.transcript),
            lead_name=args.lead,
            tier=args.tier,
            outcome=args.outcome,
            proof_url=args.proof_url,
            next_step=args.next_step,
        )
        if args.save_brain:
            log_call_outcome(
                lead=args.lead,
                outcome=args.outcome if args.outcome in ("won", "lost", "disqualified", "no_show", "follow_up") else "follow_up",
                tier=args.tier,
                archetype=args.archetype,
                missed_question=pkg["missed_question"],
            )
        if args.html_out:
            _write_text(args.html_out, postcall_html(pkg))
            if args.open:
                webbrowser.open(_file_uri(args.html_out))
        print(json.dumps(pkg, indent=2))
    elif args.cmd == "install":
        for line in install_skill([args.target], install_bin=args.bin, uninstall=args.uninstall):
            print(line)
    elif args.cmd == "teardown":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        pb = None
        pb_path = _expand_path(args.playbook) if args.playbook else None
        if pb_path and os.path.exists(pb_path):
            with open(pb_path, encoding="utf-8") as f:
                pb = f.read()
        report = engine.teardown_batch(_expand_path(args.target), llm_fn=llm, playbook_text=pb)
        if args.save_brain:
            for c in report.get("calls", []):
                missed_objs = [
                    str(o.get("type") or o.get("quote") or "")
                    for o in (c.get("objections_detected") or [])
                    if isinstance(o, dict) and not o.get("handled", True)
                ]
                drills = [str(d) for d in (c.get("coaching_drills") or []) if d]
                pos_tps = [
                    str(tp.get("quote") or tp.get("why") or "")
                    for tp in (c.get("turning_points") or [])
                    if isinstance(tp, dict) and str(tp.get("impact", "")).lower() == "positive"
                ]
                log_call_outcome(
                    lead=c.get("prospect") or c.get("call_id", "call"),
                    outcome=c.get("outcome", "follow_up") if c.get("outcome") in ("won", "lost", "disqualified", "no_show", "follow_up") else "follow_up",
                    blocker="; ".join((missed_objs or drills)[:2]),
                    winning_line="; ".join(pos_tps[:1]),
                    missed_question=drills[0] if drills else "",
                    notes=c.get("deal_diagnosis", ""),
                )
        if args.json_out:
            _write_text(args.json_out, json.dumps(report, indent=2))
        if args.html_out:
            _write_text(args.html_out, engine.teardown_html(report))
            if args.open:
                webbrowser.open(_file_uri(args.html_out))
        print(json.dumps({k: v for k, v in report.items() if k != "calls"}, indent=2))
        for c in report["calls"]:
            print(f"  - {c['call_id']} [{c['outcome']}]: {c['overall_score']}/100 | regret={c['regret_risk']} | {c['deal_diagnosis']}")
    elif args.cmd == "extract-personas":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        out_path = _expand_path(args.out)
        personas = engine.extract_personas(_expand_path(args.target), llm_fn=llm, out_path=out_path)
        print(f"extracted {len(personas)} personas -> {out_path}")
    elif args.cmd == "arena":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        with open(_expand_path(args.personas), encoding="utf-8") as f:
            personas = json.load(f)
        playbooks = []
        for p in args.playbooks:
            ep = _expand_path(p)
            with open(ep, encoding="utf-8") as f:
                playbooks.append((os.path.basename(ep), f.read()))
        results = engine.run_arena(playbooks, personas, max_turns=args.turns, seller_llm=llm, buyer_llm=llm, judge_llm=llm)
        if args.json_out:
            _write_text(args.json_out, json.dumps(results, indent=2))
        if args.html_out:
            _write_text(args.html_out, engine.arena_html(results))
            if args.open:
                webbrowser.open(_file_uri(args.html_out))
        for i, r in enumerate(results, 1):
            print(
                f"#{i} {r['playbook']}: score={r['avg_score']}/100 | advance={int(r['advance_rate']*100)}% "
                f"| clean_dq={int(r['clean_dq_rate']*100)}% | regret={r['avg_regret_risk']} | kept=${r['est_kept_revenue']:,}"
            )
    elif args.cmd == "roleplay":
        import engine

        llm = engine.make_llm(url=args.url, model=args.model, api_key=args.api_key)
        with open(_expand_path(args.personas), encoding="utf-8") as f:
            personas = json.load(f)
        chosen = next((p for p in personas if p["id"] == args.persona_id), personas[0]) if args.persona_id else personas[0]
        pb = ""
        pb_path = _expand_path(args.playbook) if args.playbook else ""
        if pb_path and os.path.exists(pb_path):
            with open(pb_path, encoding="utf-8") as f:
                pb = f.read()
        engine.run_roleplay(chosen, playbook_text=pb, max_turns=args.turns, buyer_llm=llm, judge_llm=llm)


if __name__ == "__main__":
    main(sys.argv[1:])
