import base64
import hashlib
import hmac
import time
from datetime import timedelta

from sqlalchemy import inspect, text

from set_sails.config import Workspace
from set_sails.db.models import utcnow
from set_sails.db.session import init_db, make_engine
from set_sails.integrations.close_client import verify_close_webhook
from set_sails.integrations.fathom_client import verify_fathom_webhook
from tests.conftest import REPO_WORKSPACE, meeting


async def test_sqlite_initialises_fresh_file_in_wal_mode(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path}/fresh.db")
    await init_db(engine)
    async with engine.connect() as conn:
        assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
        assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    assert tables == {"call_cards", "approval_items", "scheduled_jobs", "commission_payouts",
                      "sent_resources", "draft_diffs", "feedback_events", "eod_reports",
                      "webhook_events"}


def test_workspace_loaders_validate_repo_config():
    ws = Workspace(REPO_WORKSPACE)
    ws.validate()
    assert ws.roster.manager_ids == {"U09999999", "jordan_pm"}
    assert ws.roster.rep("jordon_eggleston").close_user_id == "user_dvIiSWcGaEUwdQTi3Fbj4kWXdu6rZRsakybH2zcVMti"
    assert ws.workflows.no_show.buckets.ten_day.touch_offsets_days == [0, 3, 7]
    assert ws.commissions.rules.closed_won.tiers[-1].max_cents is None
    ids = {r.id for r in ws.matrix.resources}
    assert {"dea_curriculum_de", "dea_roi_50k_to_350k", "dea_trustpilot"} <= ids


def test_close_hmac_verifier():
    secret, ts, body = "ab" * 32, "1700000000", b'{"event":{}}'
    sig = hmac.new(bytes.fromhex(secret), ts.encode() + body, hashlib.sha256).hexdigest()
    assert verify_close_webhook(secret, ts, body, sig)
    assert not verify_close_webhook(secret, ts, body + b" ", sig)
    assert not verify_close_webhook(secret, "1700000001", body, sig)


def _fathom_sig(secret: str, wid: str, ts: str, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    mac = hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def test_fathom_standard_webhooks_verifier():
    secret = "whsec_" + base64.b64encode(b"secret-key").decode()
    ts, body = str(int(time.time())), b'{"recording_id": 1}'
    header = "v1,bogus " + _fathom_sig(secret, "msg_1", ts, body)
    assert verify_fathom_webhook(secret, "msg_1", ts, body, header)
    assert not verify_fathom_webhook(secret, "msg_1", ts, body + b"x", header)
    assert not verify_fathom_webhook(secret, "msg_2", ts, body, header)
    old = str(int(time.time()) - 301)
    assert not verify_fathom_webhook(secret, "msg_1", old, body, _fathom_sig(secret, "msg_1", old, body))


async def test_fakes_round_trip(deps):
    close = deps.close
    assert (await close.get_lead("lead_1"))["display_name"] == "Sam Prospect"
    assert await close.find_lead_by_email("sam@prospect.com") == "lead_1"
    close.meetings.append(meeting())
    assert len(await close.list_meetings(utcnow() - timedelta(hours=1), lead_id="lead_1")) == 1
    sent = await close.send_email("lead_1", "cont_1", ["sam@prospect.com"], "Hi", "Body")
    assert sent["id"].startswith("acti_") and close.called("send_email")[0]["subject"] == "Hi"
    report = await close.get_activity_report("orga_1", "2026-01-01", "2026-01-02")
    assert report["aggregations"]["totals"]["emails.sent.all.count"] == 7
    deps.fathom.meetings.append({"recorded_by": {"email": "alex@company.com"}, "recording_id": 1})
    assert len(await deps.fathom.list_meetings(utcnow(), ["alex@company.com"])) == 1
