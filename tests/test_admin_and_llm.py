"""Admin UI auth, closer onboarding, config validation, and LLM_BASE_URL wiring."""

from __future__ import annotations

import base64

from fastapi.testclient import TestClient

from set_sails.config import Settings
from set_sails.integrations.llm_client import OpenAILLMClient, make_llm_client
from set_sails.main import create_app


def _basic(password: str) -> dict[str, str]:
    tok = base64.b64encode(f"admin:{password}".encode()).decode()
    return {"Authorization": f"Basic {tok}"}


def test_llm_base_url_passed_to_openai_client():
    s = Settings(llm_provider="openai", llm_base_url="https://api.deepseek.com",
                 llm_api_key="sk-test")
    client = make_llm_client(s)
    assert isinstance(client, OpenAILLMClient)
    assert str(client.client.base_url).rstrip("/") == "https://api.deepseek.com"


def test_admin_auth_and_onboarding(deps):
    deps.settings.admin_password = ""
    app = create_app(deps=deps, run_scheduler=False)
    with TestClient(app) as client:
        assert client.get("/admin").status_code == 503

        deps.settings.admin_password = "secret-pass"
        assert client.get("/admin").status_code == 401
        assert client.get("/approvals").status_code == 401

        hdr = _basic("secret-pass")
        # Root redirects to /admin
        assert client.get("/", follow_redirects=False).status_code == 302

        # Setup tab includes 1-click Slack manifest link
        r_setup = client.get("/admin?tab=setup", headers=hdr)
        assert r_setup.status_code == 200 and "api.slack.com/apps?new_app=1&manifest_yaml=" in r_setup.text

        # Team tab lists Alex Rivera
        r = client.get("/admin?tab=team", headers=hdr)
        assert r.status_code == 200 and "Alex Rivera" in r.text

        # Add a new closer & toggle pilot mode
        r2 = client.post("/admin/add-closer", headers=hdr, follow_redirects=False, data={
            "slug": "jordan_test", "name": "Jordan Test", "email": "jordan@company.com",
            "close_user_id": "user_j1", "slack_user_id": "U9999",
            "timezone": "America/New_York", "eod_hour_local": "17", "pilot_draft_only": "true",
        })
        assert r2.status_code == 303
        assert deps.ws.roster.rep("jordan_test").name == "Jordan Test"
        assert (deps.ws.root / "reps/jordan_test/voice.md").exists()

        r_tog = client.post("/admin/toggle-closer", headers=hdr, follow_redirects=False,
                            data={"slug": "jordan_test", "field": "pilot_draft_only"})
        assert r_tog.status_code == 303
        assert deps.ws.roster.rep("jordan_test").pilot_draft_only is False

        # Generate CEO brief on demand and view Reports tab
        r_gen = client.post("/admin/generate-brief", headers=hdr, follow_redirects=False)
        assert r_gen.status_code == 303 and "CEO+brief+generated" in r_gen.headers["location"]
        r_rep = client.get("/admin?tab=reports", headers=hdr)
        assert r_rep.status_code == 200 and "CEO Daily Brief" in r_rep.text and "Commission Ledger" in r_rep.text

        # Invalid YAML is rejected without overwriting
        before = (deps.ws.root / "reps/roster.yaml").read_text()
        r3 = client.post("/admin/save-file", headers=hdr, follow_redirects=False,
                         data={"file": "reps/roster.yaml", "content": "managers: not-a-list"})
        assert r3.status_code == 303 and "Validation%20failed" in r3.headers["location"]
        assert (deps.ws.root / "reps/roster.yaml").read_text() == before

        # Test AI renders card + draft using fake LLM
        r4 = client.post("/admin/test-ai", headers=hdr, data={"rep_slug": "jordan_test"})
        assert r4.status_code == 200 and "Compacted Call Card" in r4.text

        # Remove closer & manager cleanly
        r_rm = client.post("/admin/remove-closer", headers=hdr, follow_redirects=False,
                           data={"slug": "jordan_test"})
        assert r_rm.status_code == 303 and deps.ws.roster.rep_by(slug="jordan_test") is None
        r_rm_all = client.post("/admin/remove-closer", headers=hdr, follow_redirects=False,
                               data={"slug": "alex_rivera"})
        assert r_rm_all.status_code == 303 and not deps.ws.roster.reps
        r_empty = client.post("/admin/test-ai", headers=hdr, data={})
        assert r_empty.status_code == 200 and "Add at least one closer" in r_empty.text


def test_webhook_verifiers_reject_empty_secrets():
    import base64
    import hashlib
    import hmac
    import time

    from set_sails.integrations.close_client import verify_close_webhook
    from set_sails.integrations.fathom_client import verify_fathom_webhook

    raw = b'{"ok":true}'
    ts = str(int(time.time()))
    empty_close_sig = hmac.new(b"", ts.encode() + raw, hashlib.sha256).hexdigest()
    assert not verify_close_webhook("", ts, raw, empty_close_sig)

    empty_fathom_sig = "v1," + base64.b64encode(
        hmac.new(b"", f"msg_1.{ts}.".encode() + raw, hashlib.sha256).digest()
    ).decode()
    assert not verify_fathom_webhook("", "msg_1", ts, raw, empty_fathom_sig)
    assert not verify_fathom_webhook("whsec_", "msg_1", ts, raw, empty_fathom_sig)


def test_env_store_strips_newlines(tmp_path):
    from set_sails.env_store import update_env

    p = tmp_path / ".env"
    p.write_text("# comment\nFOO=bar\n")
    update_env({"FOO": "baz\nEVIL=1\r"}, path=p)
    assert p.read_text() == "# comment\nFOO=bazEVIL=1\n"


async def test_queue_and_reporting_safe_without_slack(deps):
    from set_sails.approvals import queue
    from set_sails.db.models import ScheduledJob, utcnow
    from set_sails.workflows.reporting import run_ceo_brief

    deps.settings.slack_bot_token = ""
    item = await queue.enqueue(
        deps, idempotency_key="noslack:1", action_type="send_email", rep_slug="alex_rivera",
        lead_id="lead_1", summary="Test no slack",
        payload={"to": ["sam@prospect.com"], "subject": "Hi", "body": "Hello"},
    )
    assert item.slack_ts is None and not deps.slack.posted
    job = ScheduledJob(dedupe_key="ceo:noslack", job_type="ceo_brief", run_at=utcnow(),
                       status="running", payload_json={"report_date": utcnow().date().isoformat()})
    row = await run_ceo_brief(deps, job)
    assert row.status == "generated" and "Wins & Cash" in (row.notes_text or "")


async def test_admin_login_cookie_csrf_and_rate_limit(deps):
    import httpx

    from set_sails import admin
    from set_sails.main import create_app

    admin._AUTH_FAILURES.clear()
    deps.settings.admin_password = "super-secret-password"
    app = create_app(deps=deps, run_scheduler=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://sales.dewy.ch") as c:
            # Browser HTML request redirects to /admin/login
            r = await c.get("/admin", headers={"Accept": "text/html"})
            assert r.status_code == 303 and r.headers["location"] == "/admin/login"

            # Login page renders
            r = await c.get("/admin/login")
            assert r.status_code == 200 and "Closer Co-Pilot Sign In" in r.text

            # Wrong password fails and redirects
            r = await c.post("/admin/login", data={"password": "wrong"}, headers={"Origin": "https://sales.dewy.ch"})
            assert r.status_code == 303 and "err=" in r.headers["location"]

            # Correct password sets HttpOnly Secure SameSite=Lax cookie
            r = await c.post("/admin/login", data={"password": "super-secret-password"},
                             headers={"Origin": "https://sales.dewy.ch"})
            assert r.status_code == 303 and r.headers["location"] == "/admin"
            cookie_hdr = r.headers.get("set-cookie", "").lower()
            assert "set_sails_session=" in cookie_hdr and "httponly" in cookie_hdr and "samesite=lax" in cookie_hdr and "secure" in cookie_hdr

            # Authenticated via cookie
            assert (await c.get("/admin")).status_code == 200

            # Cross-site POST blocked with 403 (CSRF)
            r = await c.post("/admin/logout", headers={"Origin": "https://evil.example"})
            assert r.status_code == 403
            r = await c.post("/admin/logout", headers={"Sec-Fetch-Site": "cross-site"})
            assert r.status_code == 403

            # Same-origin logout works
            r = await c.post("/admin/logout", headers={"Origin": "https://sales.dewy.ch"})
            assert r.status_code == 303 and r.headers["location"] == "/admin/login"

            # Rate limit after repeated failures from another IP
            for _ in range(admin.AUTH_MAX_FAILURES):
                r = await c.post("/admin/login", data={"password": "bad"},
                                 headers={"Origin": "https://sales.dewy.ch", "X-Forwarded-For": "198.51.100.9"})
                assert r.status_code == 303
            r = await c.post("/admin/login", data={"password": "bad"},
                             headers={"Origin": "https://sales.dewy.ch", "X-Forwarded-For": "198.51.100.9"})
            assert r.status_code == 429
    admin._AUTH_FAILURES.clear()


async def test_admin_sample_call_sends_slack_card_and_requires_signing_secret(deps):
    import httpx

    from set_sails.main import create_app

    deps.settings.admin_password = "pw"
    deps.settings.slack_bot_token = "xoxb-real-token"
    deps.settings.slack_signing_secret = ""
    app = create_app(deps=deps, run_scheduler=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            # Without signing secret, /slack/events stays 503
            assert (await c.post("/slack/events", content=b"{}")).status_code == 503

            # Sample call test with send_to_slack=1 posts Block Kit card to rep DM
            r = await c.post("/admin/test-ai", data={"rep_slug": "alex_rivera", "send_to_slack": "1"},
                             auth=("admin", "pw"))
            assert r.status_code == 200 and "Sent approval card to Slack DM" in r.text
            assert len(deps.slack.posted) == 1
            assert deps.slack.posted[0]["channel"] == deps.ws.roster.rep("alex_rivera").slack_user_id


async def test_admin_proxy_signin_next_redirect_and_setup_links(deps, monkeypatch, tmp_path):
    import httpx

    from set_sails import admin
    from set_sails.main import create_app

    admin._AUTH_FAILURES.clear()
    env_file = tmp_path / ".env"
    monkeypatch.setattr(admin, "update_env", lambda u: __import__("set_sails.env_store", fromlist=["update_env"]).update_env(u, path=env_file))

    deps.settings.admin_password = "pw123"
    app = create_app(deps=deps, run_scheduler=False)
    async with app.router.lifespan_context(app):
        # Simulate TLS-terminating proxy where app sees http:// but browser sends https:// Origin
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://sales.dewy.ch") as c:
            assert (await c.get("/admin/app.js")).status_code == 200

            r_redir = await c.get("/admin?tab=setup", headers={"Accept": "text/html"})
            assert r_redir.status_code == 303
            assert r_redir.headers["location"].startswith("/admin/login?next=")

            r_login = await c.post(
                "/admin/login",
                data={"password": "pw123", "next": "/admin?tab=setup"},
                headers={"Origin": "https://sales.dewy.ch", "X-Forwarded-Proto": "https, http"},
            )
            assert r_login.status_code == 303 and r_login.headers["location"] == "/admin?tab=setup"
            assert "secure" in r_login.headers.get("set-cookie", "").lower()
            sess_cookie = r_login.cookies[admin.SESSION_COOKIE]
            ck_hdr = {"Cookie": f"{admin.SESSION_COOKIE}={sess_cookie}"}

            # Already signed in visits /admin/login -> redirected straight to /admin
            r_again = await c.get("/admin/login", headers=ck_hdr)
            assert r_again.status_code == 303 and r_again.headers["location"] == "/admin"

            # Setup page renders direct 1-click links for non-technical users
            r_setup = await c.get("/admin?tab=setup", headers=ck_hdr)
            assert r_setup.status_code == 200
            for expected in (
                "api.slack.com/apps?new_app=1&manifest_yaml=",
                "app.close.com/settings/api/",
                "fathom.video/customize",
                "platform.deepseek.com/api_keys",
                "Where do I find my Slack keys?",
            ):
                assert expected in r_setup.text

            # Saving AI settings writes LLM_API_KEY and LLM_BASE_URL
            r_save = await c.post(
                "/admin/setup/safety",
                data={
                    "pilot_draft_only": "true",
                    "llm_api_key": "sk-new-key",
                    "llm_provider": "openai",
                    "llm_base_url": "https://api.deepseek.com",
                    "llm_model_closer": "deepseek-chat",
                    "llm_model_pm": "deepseek-chat",
                },
                headers={**ck_hdr, "Origin": "https://sales.dewy.ch"},
            )
            assert r_save.status_code == 303
            env_text = env_file.read_text()
            assert "LLM_API_KEY=sk-new-key" in env_text
            assert "LLM_BASE_URL=https://api.deepseek.com" in env_text
    admin._AUTH_FAILURES.clear()
