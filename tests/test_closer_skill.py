import base64
import importlib
import json
import pathlib
import subprocess
import sys

import pytest

S = pathlib.Path(__file__).parent.parent / "skills" / "closer" / "scripts"
SKILL_ROOT = S.parent
SAMPLES = SKILL_ROOT / "samples"
sys.path.insert(0, str(S))
closer = importlib.import_module("closer")
engine = importlib.import_module("engine")


def test_reminder_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(closer, "STORE", str(tmp_path / "r.json"))
    fired = []
    monkeypatch.setattr(closer, "notify", fired.append)
    closer.save([{"id": "1", "due": 0, "msg": "hi", "open": None}])
    closer.main(["check"])
    assert fired == ["hi"] and closer.load() == []
    assert closer.seconds("25m") == 1500 and closer.seconds("10d") == 864000


def test_brief_escapes_html():
    doc = closer.brief_html({"title": "<script>alert(1)</script>", "A": ["<b>xss</b>", "javascript:alert(2)"]})
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "&lt;b&gt;xss&lt;/b&gt;" in doc
    assert 'href="javascript:' not in doc


def test_install_and_uninstall_skill(tmp_path):
    res = closer.install_skill(["all"], install_bin=True, home_override=str(tmp_path))
    assert len(res) == 4
    assert (tmp_path / ".claude/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".codex/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".gemini/skills/closer/SKILL.md").exists()
    assert (tmp_path / ".local/bin/closer").is_symlink()
    rem = closer.install_skill(["all"], install_bin=True, uninstall=True, home_override=str(tmp_path))
    assert len(rem) == 4
    assert not (tmp_path / ".claude/skills/closer").exists()


def test_extract_json_handles_think_and_fences():
    raw = '<think>internal reasoning</think>\n```json\n{"overall_score": 88, "ok": true}\n```'
    assert engine.extract_json(raw) == {"overall_score": 88, "ok": True}


def test_load_transcript_json_and_text(tmp_path):
    meta = engine.load_transcript(str(SAMPLES / "transcripts" / "sample_won_20k.json"))
    assert meta["outcome"] == "won" and meta["price"] == 22500
    assert "Marcus" in meta["text"]

    txt = tmp_path / "call.txt"
    txt.write_text("Rep: Hi\nProspect: Hello\n", encoding="utf-8")
    meta2 = engine.load_transcript(str(txt))
    assert meta2["call_id"] == "call" and "Rep: Hi" in meta2["text"]


def test_teardown_batch_and_html(tmp_path):
    def fake_llm(messages, temperature=0.2, max_tokens=900, json_mode=False):
        user = messages[-1]["content"]
        is_lost = "sample_lost_15k" in user
        return json.dumps({
            "scores": {k: (3 if is_lost else 9) for k in engine.RUBRIC_KEYS},
            "overall_score": 32 if is_lost else 91,
            "regret_risk": 0.7 if is_lost else 0.1,
            "deal_diagnosis": "Premature pitch and spouse pushback." if is_lost else "Strong discovery and clean ROI framing.",
            "turning_points": [{"quote": "fast-action bonus", "impact": "negative", "why": "Fake urgency", "better_line": "Let's review this with your husband."}],
            "objections_detected": [{"type": "spouse", "quote": "talking to my husband", "handled": not is_lost}],
            "coaching_drills": ["Ask decision mechanics before price."],
            "followup_draft": "Hi, quick recap of our call.",
        })

    report = engine.teardown_batch(str(SAMPLES / "transcripts"), llm_fn=fake_llm)
    assert report["count"] == 3
    assert report["won_avg"] > report["lost_avg"]
    assert report["missed_objections"][0][0] == "spouse"
    html_out = engine.teardown_html(report)
    assert "Closer Call Teardown" in html_out and "sample_lost_15k" in html_out


def test_extract_personas(tmp_path):
    def fake_llm(messages, temperature=0.2, max_tokens=900, json_mode=False):
        return json.dumps({
            "id": "extracted_buyer",
            "name": "Alex",
            "location": "Toronto, Canada",
            "current_role": "QA Lead ($115k)",
            "target_role": "Backend Eng ($165k)",
            "package_fit": "Gold Flagship ($22.5k DE / $30k DE+AI)",
            "weekly_hours": 10,
            "financial_state": "$20k savings",
            "decision_makers": "Joint with spouse",
            "hidden_doubts": ["Tight market"],
            "buying_trigger": "Clear ROI math",
            "tone": "Analytical",
        })

    out_file = tmp_path / "personas.json"
    personas = engine.extract_personas(str(SAMPLES / "transcripts" / "sample_won_20k.json"), llm_fn=fake_llm, out_path=str(out_file))
    assert len(personas) == 1 and out_file.exists()


def test_text_to_text_arena_and_html():
    personas = json.loads((SAMPLES / "personas.json").read_text(encoding="utf-8"))[:2]
    turn_counter = {"n": 0}

    def fake_llm(messages, temperature=0.3, max_tokens=900, json_mode=False):
        sys_msg = messages[0]["content"]
        if "VP of High-Ticket Sales" in sys_msg:
            is_pushy = "pushy" in messages[-1]["content"]
            return json.dumps({
                "scores": {k: (4 if is_pushy else 9) for k in engine.RUBRIC_KEYS},
                "overall_score": 40 if is_pushy else 88,
                "regret_risk": 0.65 if is_pushy else 0.12,
                "deal_diagnosis": "Pushy tactics triggered walk away." if is_pushy else "Consultative ROI math earned commitment.",
                "turning_points": [],
                "objections_detected": [],
                "coaching_drills": [],
                "followup_draft": "Recap.",
            })
        if "roleplaying a realistic prospective buyer" in sys_msg:
            turn_counter["n"] += 1
            rep_last = messages[-1]["content"].lower()
            if "today only" in rep_last:
                return json.dumps({"reply": "Too pushy, I'm out.", "status": "walk_away", "price_agreed": 0, "internal_thought": "Fake urgency."})
            if turn_counter["n"] % 2 == 0:
                return json.dumps({"reply": "That ROI math makes sense, let's enroll in Gold Flagship at $22.5k.", "status": "buy", "price_agreed": 22500, "internal_thought": "Clear value."})
            return json.dumps({"reply": "How is this different from learning free on YouTube?", "status": "continue", "price_agreed": 0, "internal_thought": "Testing DIY."})
        # Seller
        if "today only" in sys_msg.lower():
            return "Sign today only for a fast-action discount!"
        return "You can learn concepts free, but Gold Flagship at $22.5k gives you unlimited 1:1 SME reviews and Job Apply to cut 6 months of lost comp."

    results = engine.run_arena(
        [("consultative.md", "Use peer discovery and honest ROI math."), ("pushy.md", "Push today only discounts.")],
        personas,
        max_turns=3,
        seller_llm=fake_llm,
        buyer_llm=fake_llm,
        judge_llm=fake_llm,
    )
    assert results[0]["playbook"] == "consultative.md"
    assert results[0]["avg_score"] > results[1]["avg_score"]
    assert results[0]["est_kept_revenue"] > results[1]["est_kept_revenue"]
    html_out = engine.arena_html(results)
    assert "Closer Playbook Arena" in html_out and "consultative.md" in html_out


def _decode_ps(cmd):
    idx = cmd.index("-EncodedCommand") + 1
    return base64.b64decode(cmd[idx]).decode("utf-16-le")


def test_windows_notify_uses_encoded_powershell_toast(monkeypatch):
    calls = []
    monkeypatch.setattr(closer.platform, "system", lambda: "Windows")
    # Even when pwsh is installed, WinRT toast must prefer Windows PowerShell 5.1
    monkeypatch.setattr(closer.shutil, "which", lambda name: f"{name}.exe" if name in ("pwsh", "powershell") else None)
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)))

    closer.notify("Call <Marcus> & 'Sarah' in 10m")
    assert len(calls) == 1
    cmd, kw = calls[0]
    assert cmd[0] == "powershell.exe"
    assert "creationflags" in kw
    decoded = _decode_ps(cmd)
    assert "ToastNotificationManager" in decoded
    assert "Call &lt;Marcus&gt; &amp; ''Sarah'' in 10m" in decoded
    assert "WindowsPowerShell\\v1.0\\powershell.exe" in decoded


def test_windows_schedule_and_cleanup_native(monkeypatch):
    calls = []
    monkeypatch.setattr(closer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(closer.shutil, "which", lambda name: f"{name}.exe")
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: calls.append(cmd))

    item = {"id": "123-4", "due": 9999999999, "msg": "Prep call", "open": None}
    backend = closer._schedule_native(item, 45)
    assert backend == "taskscheduler"
    decoded = _decode_ps(calls[0])
    assert "Register-ScheduledTask" in decoded
    assert "Closer-123-4" in decoded
    assert "AddSeconds(45)" in decoded

    closer._cleanup_native("123-4")
    assert calls[1] == ["schtasks", "/Delete", "/TN", "Closer-123-4", "/F"]


def test_windows_detached_fallback_uses_creationflags(tmp_path, monkeypatch):
    monkeypatch.setattr(closer, "STORE", str(tmp_path / "r.json"))
    monkeypatch.setattr(closer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(closer, "_schedule_native", lambda item, delay_sec: None)
    popen_calls = []
    monkeypatch.setattr(closer.subprocess, "Popen", lambda cmd, **kw: popen_calls.append((cmd, kw)))

    closer.remind("15s", "Check brief")
    assert len(popen_calls) == 1
    _, kwargs = popen_calls[0]
    assert "start_new_session" not in kwargs
    assert "creationflags" in kwargs


def test_windows_install_fallback_copy_and_cmd_wrapper(tmp_path, monkeypatch):
    monkeypatch.setattr(closer.platform, "system", lambda: "Windows")

    def fail_symlink(*args, **kwargs):
        raise OSError("WinError 1314 privilege not held")

    def fail_mklink(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "cmd")

    monkeypatch.setattr(closer.os, "symlink", fail_symlink)
    monkeypatch.setattr(closer.subprocess, "run", fail_mklink)

    res = closer.install_skill(["claude"], install_bin=True, home_override=str(tmp_path))
    assert any(r.startswith("copied claude:") for r in res)
    assert (tmp_path / ".claude/skills/closer/SKILL.md").exists()
    cmd_wrapper = tmp_path / ".local/bin/closer.cmd"
    assert cmd_wrapper.exists()
    assert "@echo off" in cmd_wrapper.read_text(encoding="utf-8")

    rem = closer.install_skill(["claude"], install_bin=True, uninstall=True, home_override=str(tmp_path))
    assert len(rem) == 2
    assert not (tmp_path / ".claude/skills/closer").exists()
    assert not cmd_wrapper.exists()


def test_macos_subminute_skips_launchd_and_cleanup_removes_plist(tmp_path, monkeypatch):
    monkeypatch.setattr(closer.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(closer.shutil, "which", lambda name: "/bin/launchctl" if name == "launchctl" else None)
    monkeypatch.setattr(closer.os.path, "expanduser", lambda p: p.replace("~", str(tmp_path)))
    calls = []
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: calls.append(cmd))

    item = {"id": "mac-1", "due": 1700000000, "msg": "Hi", "open": None}
    assert closer._schedule_native(item, 15) is None
    assert closer._schedule_native(item, 120) == "launchd"
    plist = tmp_path / "Library/LaunchAgents/com.closer.timer.mac-1.plist"
    assert plist.exists()

    closer._cleanup_native("mac-1")
    assert not plist.exists()
    assert any("unload" in c for c in calls)


def test_file_uri_and_lifecycle_status_init(tmp_path, monkeypatch, capsys):
    brief = tmp_path / "briefs" / "test.html"
    brief.parent.mkdir(parents=True)
    brief.write_text("<h1>Hi</h1>", encoding="utf-8")
    assert closer._file_uri(str(brief)).startswith("file:///")

    monkeypatch.setattr(closer, "STORE", str(tmp_path / "reminders.json"))
    monkeypatch.setattr(closer, "PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setattr(closer, "BRIEFS_DIR", str(tmp_path / "empty_briefs"))

    assert closer.get_status()["state"] == "first_run"
    closer.main(["init", "--rep", "Jordon Eggleston", "--crm", "close_mcp"])
    capsys.readouterr()
    st = closer.get_status()
    assert st["state"] == "returning"
    assert st["profile"]["rep"] == "Jordon Eggleston"
    assert st["profile"]["crm"] == "close_mcp"


def test_nested_guides_exist():
    expected = [
        SKILL_ROOT / "SKILL.md",
        SKILL_ROOT / "guides/lifecycle/first-run.md",
        SKILL_ROOT / "guides/lifecycle/returning.md",
        SKILL_ROOT / "guides/workflows/prep.md",
        SKILL_ROOT / "guides/workflows/followup.md",
        SKILL_ROOT / "guides/workflows/review.md",
    ]
    for path in expected:
        assert path.exists(), f"Missing guide: {path}"


def test_close_auth_calls_and_lead_context(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(closer, "STORE", str(tmp_path / "reminders.json"))
    monkeypatch.setattr(closer, "PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setattr(closer, "CREDS", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(closer, "BRIEFS_DIR", str(tmp_path / "briefs"))
    monkeypatch.delenv("CLOSE_API_KEY", raising=False)

    now = datetime.now(timezone.utc)
    soon = (now + timedelta(hours=2)).isoformat()
    later = (now + timedelta(hours=5)).isoformat()
    old = (now - timedelta(days=2)).isoformat()

    def fake_close_get(path, params=None, api_key=None):
        if path == "/me/":
            return {"id": "user_j", "first_name": "Jordon", "last_name": "Eggleston", "email": "jordon@dea.com"}
        if path == "/user/":
            return {"data": [{"id": "user_j", "first_name": "Jordon", "last_name": "Eggleston", "email": "jordon@dea.com"}]}
        if path == "/activity/meeting/":
            return {
                "has_more": False,
                "data": [
                    {"id": "m_old", "lead_id": "lead_1", "user_id": "user_j", "title": "Old", "starts_at": old, "ends_at": old, "attendees": []},
                    {"id": "m_other", "lead_id": "lead_2", "user_id": "user_other", "title": "Other Rep", "starts_at": soon, "ends_at": soon, "attendees": []},
                    {"id": "m_later", "lead_id": "lead_3", "user_id": "user_j", "title": "Later Call", "starts_at": later, "ends_at": later, "attendees": [{"email": "b@x.com"}]},
                    {"id": "m_soon", "lead_id": "lead_1", "user_id": "user_j", "title": "Marcus Discovery", "starts_at": soon, "ends_at": soon, "attendees": [{"email": "marcus@x.com"}]},
                ],
            }
        if path.startswith("/lead/"):
            return {
                "id": "lead_1",
                "display_name": "Marcus Chen",
                "status_label": "Discovery",
                "contacts": [{"name": "Marcus Chen", "title": "QA Lead", "emails": [{"email": "marcus@x.com"}], "phones": []}],
                "custom": {"visa_status": "Canada PR"},
                "opportunities": [{"status_label": "Active", "value_formatted": "$22,500", "note": "Gold Flagship"}],
            }
        if path == "/activity/":
            return {"data": [{"_type": "Note", "date_created": soon, "note": "Targeting Senior DE in Toronto."}]}
        raise AssertionError(f"Unexpected path: {path}")

    monkeypatch.setattr(closer, "close_get", fake_close_get)

    assert closer.get_status()["crm_connected"] is False
    closer.main(["auth", "--close-key", "api_secret_test_123"])
    auth_out = capsys.readouterr().out
    assert "api_secret_test_123" not in auth_out
    assert json.loads(auth_out)["user"] == "Jordon Eggleston"
    assert closer.get_status()["crm_connected"] is True

    calls = closer.fetch_upcoming_calls(rep="Jordon Eggleston", hours=24)
    assert calls["count"] == 2
    assert calls["calls"][0]["meeting_id"] == "m_soon"
    assert calls["calls"][0]["lead_name"] == "Marcus Chen"

    ctx = closer.fetch_lead_context("lead_1")
    assert ctx["name"] == "Marcus Chen"
    assert ctx["custom"]["visa_status"] == "Canada PR"
    assert len(ctx["recent_activities"]) == 1


def test_connect_localhost_form_saves_key_and_shuts_down(tmp_path, monkeypatch):
    import re
    import threading
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    monkeypatch.setattr(closer, "STORE", str(tmp_path / "reminders.json"))
    monkeypatch.setattr(closer, "PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setattr(closer, "CREDS", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(closer, "CONNECT_STATE", str(tmp_path / "connect.json"))
    monkeypatch.setattr(closer, "BRIEFS_DIR", str(tmp_path / "briefs"))
    monkeypatch.delenv("CLOSE_API_KEY", raising=False)
    monkeypatch.setattr(
        closer,
        "close_get",
        lambda path, params=None, api_key=None: {
            "id": "u1",
            "first_name": "Jordon",
            "last_name": "Eggleston",
            "email": "jordon@dea.com",
        },
    )

    out = {}

    def run_srv():
        out["res"] = closer.serve_connect_form(rep="Jordon Eggleston", timeout_sec=10, verify=True, open_browser=False)

    t = threading.Thread(target=run_srv, daemon=True)
    t.start()

    state_file = tmp_path / "connect.json"
    for _ in range(60):
        if state_file.exists():
            break
        time.sleep(0.05)
    url = json.loads(state_file.read_text(encoding="utf-8"))["url"]

    page = urllib.request.urlopen(url, timeout=5).read().decode("utf-8")
    assert "Connect Close CRM" in page
    token = re.search(r'name=token value="([^"]+)"', page).group(1)

    # Bad token must be rejected
    bad_req = urllib.request.Request(
        url + "connect",
        data=urllib.parse.urlencode({"token": "wrong", "api_key": "k"}).encode("utf-8"),
        method="POST",
    )
    try:
        urllib.request.urlopen(bad_req, timeout=5)
        raise AssertionError("Expected 403 for bad token")
    except urllib.error.HTTPError as exc:
        assert exc.code == 403

    # Valid submission saves credentials, updates profile, and shuts server down
    good_req = urllib.request.Request(
        url + "connect",
        data=urllib.parse.urlencode({"token": token, "rep": "Jordon Eggleston", "api_key": "api_live_key_999"}).encode("utf-8"),
        method="POST",
    )
    resp = urllib.request.urlopen(good_req, timeout=5).read().decode("utf-8")
    assert "Connected" in resp and "Jordon Eggleston" in resp

    t.join(timeout=5)
    assert not t.is_alive()
    assert out["res"]["connected"] is True
    assert closer.load_close_key() == "api_live_key_999"
    assert closer.load_profile()["crm"] == "close_api"
    assert not state_file.exists()


def test_lead_signal_extraction_conflicting_zoom_and_linkedin(monkeypatch):
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).isoformat()

    def fake_close_get(path, params=None, api_key=None):
        if path == "/lead/lead_vic/":
            return {
                "id": "lead_vic",
                "display_name": "Vic Patel",
                "status_label": "Qualified",
                "url": "https://www.linkedin.com/in/vicpatel",
                "contacts": [{"name": "Vic Patel", "title": "Director", "emails": [{"email": "vic@corp.com"}], "phones": [{"phone": "+1-312-555-0199"}]}],
                "custom": {"salary": "$200k-$300k"},
                "opportunities": [],
            }
        if path == "/activity/":
            return {
                "data": [
                    {"_type": "Meeting", "date_created": today, "location": "https://zoom.us/j/111111111?pwd=aaa"},
                    {"_type": "Email", "date_created": today, "body_text": "Join here: https://zoom.us/j/222222222?pwd=bbb"},
                    {"_type": "SMS", "date_created": today, "text": "Hey Vic, joining now!"},
                ]
            }
        raise AssertionError(path)

    monkeypatch.setattr(closer, "close_get", fake_close_get)
    ctx = closer.fetch_lead_context("lead_vic")
    assert ctx["close_url"] == "https://app.close.com/lead/lead_vic/"
    assert ctx["conflicting_meeting_links"] is True
    assert len(ctx["meeting_links"]) == 2
    assert ctx["linkedin_urls"] == ["https://www.linkedin.com/in/vicpatel"]
    assert ctx["primary_contact"]["phone"] == "+1-312-555-0199"
    assert any("Conflicting meeting links" in w for w in ctx["warnings"])
    assert any("Same-day SMS" in w for w in ctx["warnings"])


def test_cockpit_html_clickable_links_no_fact_checkboxes_and_interactive_widgets():
    doc = closer.brief_html(
        {
            "title": "Vic — 4:15 PM CT",
            "starts_at": "2026-12-16T22:15:00Z",
            "verdict": "HIGH DISQUALIFY RISK",
            "meeting_links": [
                {"label": "Invite Zoom", "url": "https://zoom.us/j/111?pwd=aaa"},
                {"label": "Email Zoom", "url": "https://zoom.us/j/222?pwd=bbb"},
            ],
            "close_url": "https://app.close.com/lead/lead_vic/",
            "linkedin_url": "https://linkedin.com/in/vic",
            "phone": "+1-312-555-0199",
            "alerts": ["Two Zoom links: https://zoom.us/j/111?pwd=aaa"],
            "meta": {"Comp": "$200k-$300k", "Visa": "US Citizen"},
            "focus_rule": "Test 30-day deadline in minute 2.",
            "opener": "Vic, let's check quickly if our track fits a 30-day timeline.",
            "xray": {"stated_vs_real": "Says culture > pay.", "buyer_style": "Peer / Direct", "facts": ["23 yrs experience"]},
            "questions": [
                {"q": "Data/AI leadership or IT transformation?", "why": "Fit gate"},
                {"q": "What breaks if it takes 90 days?", "why": "Timeline test"},
            ],
            "branches": [
                {"kind": "pitch", "label": "PITCH DIAMOND", "if": "Data/AI + 90d", "then": "Pitch $50k"},
                {"kind": "disqualify", "label": "DISQUALIFY", "if": "Hard 30d", "then": "Clean no"},
            ],
            "offer": {"recommended": "Diamond ($50k)", "downsell": "Silver ($15k)"},
            "roi": {"current_comp": 250000, "target_comp": 325000, "price": 50000},
            "objections": [{"label": "30 Days", "rebuttal": "Exec loops take 90d.", "proof": "https://example.com/roi"}],
            "resources": [{"title": "ROI Study", "url": "https://example.com/roi"}],
            "brain_tips": ["Ask about partner sign-off early."],
        }
    )
    assert 'href="https://zoom.us/j/111?pwd=aaa"' in doc
    assert 'href="https://app.close.com/lead/lead_vic/"' in doc
    assert 'href="https://linkedin.com/in/vic"' in doc
    assert 'class="alert-banner"' in doc
    assert 'class="verdict v-red"' in doc
    assert "LIVE ROI PAYBACK CALCULATOR" in doc
    assert "Live Objection Switcher" in doc
    assert "3-Branch Call Map" in doc
    assert "Copy Call Summary" in doc
    # Exactly 2 checkboxes (one per discovery question; zero on facts/alerts/meta)
    assert doc.count('type="checkbox"') == 2


def test_cockpit_html_legacy_brief_auto_promotes_watch_and_separates_questions():
    doc = closer.brief_html(
        {
            "title": "Legacy Brief",
            "Lead Snapshot": [
                "23 years experience",
                "WATCH: two Zoom links https://zoom.us/j/999?pwd=xyz",
            ],
            "Discovery Questions": ["What is your floor?"],
        }
    )
    assert 'class="alert-banner"' in doc
    assert 'href="https://zoom.us/j/999?pwd=xyz"' in doc
    assert doc.count('type="checkbox"') == 1


def test_stale_deals_and_battleplan_html(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
    fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()

    def fake_close_get(path, params=None, api_key=None):
        if path == "/user/":
            return {"data": [{"id": "u1", "first_name": "Jordon", "last_name": "Eggleston", "email": "j@dea.com"}]}
        if path == "/opportunity/":
            return {
                "data": [
                    {"lead_id": "l_stale", "lead_name": "Sarah Kim", "user_id": "u1", "status_label": "Proposal", "value_formatted": "$30,000", "date_updated": stale_ts, "note": "Checking with husband"},
                    {"lead_id": "l_fresh", "lead_name": "Fresh Lead", "user_id": "u1", "status_label": "Active", "value_formatted": "$22,500", "date_updated": fresh_ts, "note": "Just spoke"},
                ]
            }
        raise AssertionError(path)

    monkeypatch.setattr(closer, "close_get", fake_close_get)
    res = closer.fetch_stale_deals(rep="Jordon", stale_hours=48)
    assert res["count"] == 1
    assert res["deals"][0]["lead_name"] == "Sarah Kim"

    bp = closer.battleplan_html(
        {
            "rep": "Jordon",
            "calls": [{"time": "4:15 PM", "lead_name": "Vic", "verdict": "HIGH DISQUALIFY RISK", "ev": 10000, "tier": "Diamond", "focus_rule": "Test 30d", "brief_html": str(tmp_path / "vic.html")}],
            "stale_deals": [{"lead_name": "Sarah Kim", "hours_stale": 72, "value": "$30,000", "bump": "Hey Sarah, any questions from your husband?", "close_url": "https://app.close.com/lead/l_stale/"}],
        }
    )
    assert "Morning Battleplan" in bp
    assert "$10,000" in bp
    assert "Copy Bump" in bp
    assert "Open Cockpit" in bp


def test_win_brain_log_and_query_plus_remind_call(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(closer, "BRAIN_STORE", str(tmp_path / "brain.json"))
    monkeypatch.setattr(closer, "STORE", str(tmp_path / "reminders.json"))
    monkeypatch.setattr(closer, "remind", lambda delay, msg, open_path=None: None)

    closer.log_call_outcome(
        lead="Vic",
        outcome="disqualified",
        tier="Diamond $50k",
        archetype="executive_director",
        blocker="30-day timeline",
        winning_line="Let's separate escaping fast from landing the right $325k seat.",
        missed_question="partner sign-off",
    )
    brain = closer.query_brain(archetype="executive")
    assert brain["total_logged"] == 1
    assert brain["outcomes"]["disqualified"] == 1
    assert brain["top_blockers"][0][0] == "30-day timeline"
    assert "escaping fast" in brain["winning_lines"][0]["line"]

    future = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    rc = closer.remind_before_call(future, "Vic", minutes_before=10)
    assert rc["scheduled"] is True
    assert rc["delay_sec"] > 1000

    past = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    assert closer.remind_before_call(past, "Vic", minutes_before=10)["scheduled"] is False


def test_postcall_package_quotes_missed_flag_and_html(tmp_path):
    transcript = tmp_path / "call.json"
    transcript.write_text(
        json.dumps(
            {
                "transcript": [
                    {"speaker": "rep", "text": "Tell me about your current search and target comp."},
                    {"speaker": "prospect", "text": "I make $240k as a Director, budgets got cut, and I want a $325k role in 30 days."},
                    {"speaker": "rep", "text": "Got it, let's look at Diamond at $50k."},
                ]
            }
        ),
        encoding="utf-8",
    )
    pkg = closer.build_postcall_package(
        str(transcript),
        lead_name="Vic Patel",
        tier="Diamond ($50k)",
        outcome="follow_up",
        proof_url="https://example.com/roi",
        next_step="Thursday 2pm CT",
    )
    assert any("$240k" in q for q in pkg["buyer_quotes"])
    assert "spouse/partner" in pkg["missed_question"]
    assert "https://example.com/roi" in pkg["recap_email"]
    page = closer.postcall_html(pkg)
    assert "Post-Call Package" in page
    assert 'href="https://example.com/roi"' in page
    assert "Copy" in page


def test_stale_v1_briefs_and_missing_cockpit_sections_warning(tmp_path, monkeypatch, capsys):
    briefs_dir = tmp_path / "briefs"
    briefs_dir.mkdir()
    old_html = briefs_dir / "old.html"
    old_html.write_text("<!doctype html><h1>Old Brief</h1>", encoding="utf-8")
    new_html = briefs_dir / "new.html"
    new_html.write_text(closer.brief_html({"title": "New Cockpit"}), encoding="utf-8")

    monkeypatch.setattr(closer, "STORE", str(tmp_path / "reminders.json"))
    monkeypatch.setattr(closer, "PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setattr(closer, "CREDS", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(closer, "BRIEFS_DIR", str(briefs_dir))
    monkeypatch.setattr(closer, "BRAIN_STORE", str(tmp_path / "brain.json"))

    st = closer.get_status()
    assert str(new_html) in st["recent_briefs"]
    assert str(old_html) in st["stale_briefs"]

    flat = tmp_path / "flat.json"
    flat.write_text(json.dumps({"title": "Flat", "Goal": ["Close"]}), encoding="utf-8")
    closer.main(["brief", str(flat)])
    captured = capsys.readouterr()
    assert "warning: brief is missing rich cockpit sections" in captured.err
    assert "<!-- closer-cockpit-v2 -->" in captured.out


def test_audit_regressions_xss_postcall_engine_and_teardown_brain(tmp_path, monkeypatch):
    # 1. URL scheme XSS blocked across brief_html & battleplan_html
    doc = closer.brief_html({
        "title": "XSS Check",
        "close_url": "javascript:alert(1)",
        "meeting_url": "javascript:alert(2)",
        "linkedin_url": "data:text/html,evil",
        "resources": [{"title": "Bad", "url": "javascript:alert(3)"}],
    })
    assert "javascript:" not in doc
    assert "data:text/html" not in doc

    bp = closer.battleplan_html({
        "rep": "Jordon",
        "calls": [{"lead_name": "Vic", "brief_html": "javascript:alert(1)", "meeting_url": "javascript:alert(2)", "close_url": "javascript:alert(3)"}],
        "stale_deals": [{"lead_name": "A", "close_url": "javascript:alert(4)", "bump": "Hi"}],
    })
    assert "javascript:" not in bp

    # 2. postcall handles Fathom list JSON + dict speaker + blank lead name
    fathom_list = tmp_path / "fathom.json"
    fathom_list.write_text(
        json.dumps([
            {"speaker": {"display_name": "Vic"}, "text": "My current salary is $250k and I want a director role in 30 days."},
        ]),
        encoding="utf-8",
    )
    pkg = closer.build_postcall_package(str(fathom_list), lead_name="   ")
    assert any("$250k" in q for q in pkg["buyer_quotes"])
    assert "Hi there," in pkg["recap_email"]

    # 3. engine money & safe float normalization
    turn = engine._parse_buyer_turn(json.dumps({"reply": "Let's enroll", "status": "buy", "price_agreed": "$22,500"}))
    assert turn["status"] == "buy" and turn["price_agreed"] == 22500
    td = engine._normalize_teardown(
        {"scores": {"frame_and_rapport": None, "discovery_depth": "N/A"}, "overall_score": "85%", "regret_risk": None},
        {"call_id": "c1", "rep": "Jordon", "prospect": "Vic", "outcome": "won", "price": 0},
    )
    assert td["overall_score"] == 85 and td["scores"]["frame_and_rapport"] == 5 and td["regret_risk"] == 0.2

    # 4. teardown --save-brain persists real blockers & winning lines
    monkeypatch.setattr(closer, "BRAIN_STORE", str(tmp_path / "brain.json"))
    def fake_td_llm(messages, temperature=0.2, max_tokens=1100, json_mode=False):
        return json.dumps({
            "scores": {k: 8 for k in engine.RUBRIC_KEYS},
            "overall_score": 82,
            "regret_risk": 0.15,
            "deal_diagnosis": "Strong discovery, missed spouse check.",
            "turning_points": [{"quote": "What happens in 6 months if nothing changes?", "impact": "positive", "why": "Surfaced urgency", "better_line": ""}],
            "objections_detected": [{"type": "spouse", "quote": "Need to ask my wife", "handled": False}],
            "coaching_drills": ["Ask spouse alignment before quoting price."],
            "followup_draft": "Recap.",
        })
    monkeypatch.setattr(engine, "make_llm", lambda **kw: fake_td_llm)
    closer.main(["teardown", str(SAMPLES / "transcripts" / "sample_won_20k.json"), "--save-brain"])
    brain = closer.query_brain()
    assert brain["total_logged"] == 1
    assert brain["top_blockers"][0][0] == "spouse"
    assert any("6 months" in w["line"] for w in brain["winning_lines"])

    # 5. seconds() validation
    assert closer.seconds("10M") == 600
    with pytest.raises(ValueError):
        closer.seconds("0m")
    with pytest.raises(ValueError):
        closer.seconds("bad")


def test_cross_platform_brief_html_flag_tilde_and_macos_windows_helpers(tmp_path, monkeypatch):
    # 1. brief --html --open expands ~ and writes UTF-8 without shell redirection
    monkeypatch.setattr(closer.os.path, "expanduser", lambda p: str(p).replace("~", str(tmp_path)))
    opened = []
    monkeypatch.setattr(closer.webbrowser, "open", opened.append)

    brief_json = tmp_path / "briefs" / "vic.json"
    brief_json.parent.mkdir(parents=True)
    brief_json.write_text(
        json.dumps({
            "title": "Vic — 4:15 PM CT",
            "verdict": "VERIFY FIT",
            "xray": {"facts": ["23 yrs · Director"]},
            "questions": ["Scope fit?"],
            "branches": [{"kind": "pitch", "label": "PITCH", "if": "fit", "then": "close"}],
            "offer": {"recommended": "Diamond ($50k)"},
            "roi": {"current_comp": 200000, "target_comp": 280000, "price": 50000},
            "objections": [{"label": "DIY", "rebuttal": "Fair — test it."}],
        }),
        encoding="utf-8",
    )
    closer.main(["brief", "~/briefs/vic.json", "--html", "~/briefs/vic.html", "--open"])
    out_html = (tmp_path / "briefs" / "vic.html").read_text(encoding="utf-8")
    assert "Vic — 4:15 PM CT" in out_html
    assert len(opened) == 1 and opened[0].startswith("file:///")

    # 2. Windows pythonw.exe preference in Task Scheduler & normalized paths for mklink
    fake_py_dir = tmp_path / "py"
    fake_py_dir.mkdir()
    fake_py = fake_py_dir / "python.exe"
    fake_pyw = fake_py_dir / "pythonw.exe"
    fake_py.write_text("", encoding="utf-8")
    fake_pyw.write_text("", encoding="utf-8")
    monkeypatch.setattr(closer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(closer.sys, "executable", str(fake_py))
    assert closer._win_pythonw_exe() == str(fake_pyw)

    # 3. macOS launchd plist preserves CLOSER_HOME & osascript quotes cleanly
    monkeypatch.setattr(closer.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(closer.shutil, "which", lambda name: "/bin/launchctl" if name == "launchctl" else None)
    monkeypatch.setenv("CLOSER_HOME", str(tmp_path / "custom_home"))
    mac_calls = []
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: mac_calls.append(cmd))
    item = {"id": "mac-env", "due": 1700000000, "msg": 'Call "Vic" in 10m', "open": None}
    assert closer._schedule_native(item, 120) == "launchd"
    plist = (tmp_path / "Library/LaunchAgents/com.closer.timer.mac-env.plist").read_text(encoding="utf-8")
    assert "CLOSER_HOME" in plist and "custom_home" in plist
    closer.notify('Call "Vic" in 10m')
    assert any(c[0] == "osascript" and '\\"Vic\\"' in c[2] for c in mac_calls)
