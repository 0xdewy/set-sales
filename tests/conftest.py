"""Injected fakes for Close, Fathom, LLM and Slack. Production code has no mock branches."""

from __future__ import annotations

import asyncio
import itertools
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from set_sails.config import Settings, Workspace
from set_sails.db.models import utcnow
from set_sails.db.session import init_db, make_engine, make_sessionmaker
from set_sails.deps import Deps
from set_sails.integrations.close_client import parse_dt

REPO_WORKSPACE = Path(__file__).resolve().parents[1] / "workspace"
REP_SLACK = "U01234567"
MANAGER_SLACK = "U09999999"
_ids = itertools.count(1)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class FakeCloseClient:
    def __init__(self):
        self.leads: dict[str, dict] = {}
        self.meetings: list[dict] = []
        self.activities: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.report = {"aggregations": {"totals": {"emails.sent.all.count": 7}}}
        self.send_delay = 0.0

    def _log(self, name: str, **kw) -> dict:
        self.calls.append((name, kw))
        return {"id": f"acti_{next(_ids)}", **kw}

    def called(self, name: str) -> list[dict]:
        return [kw for n, kw in self.calls if n == name]

    async def get_lead(self, lead_id):
        return self.leads[lead_id]

    async def find_lead_by_email(self, email):
        for lead in self.leads.values():
            for c in lead.get("contacts", []):
                if any(e["email"] == email for e in c.get("emails", [])):
                    return lead["id"]
        return None

    async def update_lead_custom_fields(self, lead_id, fields):
        self.leads[lead_id].update({f"custom.{k}": v for k, v in fields.items()})
        return self._log("update_lead_custom_fields", lead_id=lead_id, fields=fields)

    async def list_meetings(self, starts_after, ends_before=None, lead_id=None):
        return [m for m in self.meetings
                if parse_dt(m["starts_at"]) >= starts_after
                and (ends_before is None or parse_dt(m["ends_at"]) <= ends_before)
                and (lead_id is None or m["lead_id"] == lead_id)]

    async def list_recent_activities(self, lead_id, limit=15):
        return self.activities.get(lead_id, [])[:limit]

    async def create_note(self, lead_id, note):
        self.activities.setdefault(lead_id, []).insert(0, {"_type": "Note", "note": note})
        return self._log("create_note", lead_id=lead_id, note=note)

    async def send_email(self, lead_id, contact_id, to, subject, body_text, sender=None):
        await asyncio.sleep(self.send_delay)
        return self._log("send_email", lead_id=lead_id, contact_id=contact_id, to=to,
                         subject=subject, body_text=body_text, sender=sender)

    async def send_sms(self, lead_id, contact_id, local_phone, remote_phone, text):
        return self._log("send_sms", lead_id=lead_id, remote_phone=remote_phone, text=text)

    async def create_custom_activity(self, lead_id, custom_activity_type_id, fields):
        return self._log("create_custom_activity", lead_id=lead_id,
                         custom_activity_type_id=custom_activity_type_id, fields=fields)

    async def update_opportunity(self, opportunity_id, status_id=None, value_cents=None, note=None):
        return self._log("update_opportunity", opportunity_id=opportunity_id,
                         status_id=status_id, value_cents=value_cents)

    async def create_task(self, lead_id, assigned_to, text, due_date):
        return self._log("create_task", lead_id=lead_id, assigned_to=assigned_to, text=text,
                         due_date=due_date)

    async def get_activity_report(self, org_id, date_start, date_end):
        self._log("get_activity_report", date_start=date_start, date_end=date_end)
        return self.report


class FakeFathomClient:
    def __init__(self):
        self.meetings: list[dict] = []

    async def list_meetings(self, created_after, recorded_by):
        return [m for m in self.meetings if m["recorded_by"]["email"] in recorded_by]


CARD = {
    "call_type": "strategy_call", "outcome": "follow_up_needed",
    "goals": ["scale_revenue"], "pains": ["price", "roi"], "objections": ["timing"],
    "package_discussed": "Growth package", "pricing_finances": "$6,000 total, $1,500 deposit",
    "budget_timeline": "Q1", "commitments": ["review ROI"], "next_call_booked": False,
    "verbatim_quotes": ["We need to see payback."],
    "summary_2_sentences": "Prospect wants predictable revenue. Price is the main objection.",
}


class FakeLLM:
    def __init__(self):
        self.calls: list[dict] = []

    async def complete_json(self, model, system, user, max_tokens=1500):
        self.calls.append({"model": model, "system": system, "user": user})
        if "Call Card" in system:
            return dict(CARD)
        if "messages for a sales closer" in system:
            if '"subject"' in system:
                return {"subject": "Recap from today", "body": "Hey Sam, quick recap.",
                        "resource_id": "dea_roi_50k_to_350k"}
            return {"text": "Hey Sam, quick one.", "resource_id": None}
        if "CEO's daily brief" in system:
            return {"brief_markdown": "Wins & Cash: steady."}
        if "voice.md" in system and "edits" in user:
            return {"voice_md_snippet": "- Say 'chat', not 'meeting'."}
        return {"report_markdown": "bad_tone x1"}


class FakeSlack:
    def __init__(self):
        self.posted: list[dict] = []
        self.updated: list[dict] = []
        self.scheduled: list[dict] = []
        self._ts = itertools.count(1)

    async def chat_postMessage(self, **kw):
        self.posted.append(kw)
        return {"ok": True, "channel": kw["channel"], "ts": f"{next(self._ts)}.0"}

    async def chat_update(self, **kw):
        self.updated.append(kw)
        return {"ok": True}

    async def chat_scheduleMessage(self, **kw):
        self.scheduled.append(kw)
        return {"ok": True}


def lead(lead_id="lead_1", **custom) -> dict:
    return {"id": lead_id, "display_name": "Sam Prospect",
            "contacts": [{"id": "cont_1", "emails": [{"email": "sam@prospect.com"}],
                          "phones": [{"phone": "+15550001111"}]}], **custom}


def meeting(meeting_id="acti_meet1", lead_id="lead_1", starts=None, minutes=45,
            status="completed") -> dict:
    starts = starts or utcnow() - timedelta(minutes=minutes)
    return {"id": meeting_id, "lead_id": lead_id, "user_id": "user_abc123", "title": "Strategy Call",
            "status": status, "starts_at": _iso(starts),
            "ends_at": _iso(starts + timedelta(minutes=minutes)),
            "attendees": [{"email": "alex@company.com", "user_id": "user_abc123"},
                          {"email": "sam@prospect.com", "contact_id": "cont_1"}]}


def fathom_payload(recording_id=123, start=None) -> dict:
    start = start or utcnow() - timedelta(minutes=45)
    return {
        "title": "Strategy Call", "recording_id": recording_id,
        "url": f"https://fathom.video/calls/{recording_id}",
        "share_url": f"https://fathom.video/share/{recording_id}",
        "recording_start_time": _iso(start),
        "recording_end_time": _iso(start + timedelta(minutes=45)),
        "transcript_language": "en",
        "calendar_invitees": [
            {"name": "Alex", "email": "alex@company.com", "is_external": False},
            {"name": "Sam", "email": "sam@prospect.com", "is_external": True}],
        "recorded_by": {"name": "Alex Rivera", "email": "alex@company.com"},
        "transcript": [
            {"speaker": {"display_name": "Sam"}, "text": "We need to see payback.",
             "timestamp": "00:01:00"}],
        "crm_matches": {"contacts": [{"name": "Sam", "email": "sam@prospect.com",
                                      "record_url": "https://app.close.com/lead/lead_1/"}]},
    }


@pytest.fixture
def workspace(tmp_path) -> Workspace:
    """Isolated workspace with a synthetic test rep so tests stay decoupled from production roster."""
    root = tmp_path / "workspace"
    shutil.copytree(REPO_WORKSPACE, root)
    roster = {
        "managers": [{"slug": "jordan_pm", "name": "Jordan Lee", "slack_user_id": MANAGER_SLACK}],
        "reps": [{
            "slug": "alex_rivera", "name": "Alex Rivera", "email": "alex@company.com",
            "close_user_id": "user_abc123", "slack_user_id": REP_SLACK,
            "timezone": "America/New_York", "eod_hour_local": 17,
            "voice_file": "reps/alex_rivera/voice.md", "pilot_draft_only": False, "active": True,
        }],
    }
    (root / "reps/roster.yaml").write_text(yaml.safe_dump(roster))
    return Workspace(root)


async def make_deps(workspace: Workspace, url: str) -> Deps:
    engine = make_engine(url)
    await init_db(engine)
    settings = Settings(_env_file=None, database_url=url, workspace_dir=workspace.root,
                        pilot_draft_only=False, slack_pm_channel_id="C_PM",
                        slack_ceo_channel_id="C_CEO", close_org_id="orga_1",
                        slack_bot_token="xoxb-test", slack_signing_secret="test",
                        close_webhook_secret="ab" * 32,
                        fathom_webhook_secret="whsec_c2VjcmV0LWtleS1mb3ItdGVzdHM=")
    close = FakeCloseClient()
    close.leads["lead_1"] = lead()
    return Deps(settings=settings, ws=workspace, sessions=make_sessionmaker(engine),
                close=close, fathom=FakeFathomClient(), llm=FakeLLM(), slack=FakeSlack())


@pytest.fixture
async def deps(workspace, tmp_path):
    d = await make_deps(workspace, f"sqlite+aiosqlite:///{tmp_path}/test.db")
    yield d
    await d.sessions.kw["bind"].dispose()
