"""Unit tests for read-only Close guard, pagination, voice noise filtering, Fathom guards,
money normalization, and revenue reconciliation."""

from __future__ import annotations

import httpx
import pytest

from set_sails.agents import rep_agent
from set_sails.config import Settings
from set_sails.integrations.close_client import HttpCloseClient
from set_sails.integrations.llm_client import DEEPSEEK_DEFAULT_MODEL, resolve_model
from set_sails.workflows.readonly_audit import (
    analyze_voice_samples,
    dedupe_fathom_activities,
    filter_manual_closer_emails,
    is_draftable_fathom_call,
    reconcile_revenue_records,
)
from set_sails.workflows.resource_matcher import pick_resources
from set_sails.workflows.revenue import parse_money_to_cents, record_deal_event


async def test_http_close_client_read_only_blocks_writes_and_allows_reads():
    seen: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path))
        if req.url.path == "/api/v1/user/":
            skip = int(req.url.params.get("_skip", "0"))
            if skip == 0:
                return httpx.Response(200, json={"data": [{"id": "u1"}], "has_more": True})
            return httpx.Response(200, json={"data": [{"id": "u2"}], "has_more": False})
        return httpx.Response(200, json={"data": []})

    http = httpx.AsyncClient(base_url="https://api.close.com/api/v1", transport=httpx.MockTransport(handler))
    client = HttpCloseClient("test_key", http=http, read_only=True)
    try:
        # Pagination across >100 users works
        users = await client.list_users()
        assert [u["id"] for u in users] == ["u1", "u2"]

        # Read-only POST endpoints allowed
        await client.find_lead_by_email("a@b.com")
        await client.get_activity_report("", "2026-12-01", "2026-12-02")

        # All mutating operations blocked with PermissionError
        with pytest.raises(PermissionError):
            await client.send_email("lead_1", None, ["a@b.com"], "Hi", "Body")
        with pytest.raises(PermissionError):
            await client.update_lead_custom_fields("lead_1", {"cf_x": "1"})
        with pytest.raises(PermissionError):
            await client.update_opportunity("oppo_1", status_id="stat_1")
        with pytest.raises(PermissionError):
            await client.create_note("lead_1", "Note")
        with pytest.raises(PermissionError):
            await client.create_task("lead_1", "user_1", "Task", "2026-12-17")
    finally:
        await http.aclose()


def test_voice_filter_drops_templates_transactional_and_mass_blasts():
    emails = [
        {"direction": "outgoing", "subject": "New task assigned to you", "body_text": "See the task inside Close."},
        {"direction": "outgoing", "subject": "Your card application link", "body_text": "Apply for Wells Fargo card here."},
        {"direction": "outgoing", "subject": "Reminder: Check-in with coach", "body_text": "Calendly reminder for your call."},
        {"direction": "outgoing", "subject": "Template", "template_id": "tmpl_1", "body_text": "Hi there, template email text."},
        # Mass blast repeated 3 times
        *[{"direction": "outgoing", "subject": "hey", "body_text": "We are offering a free resume review over the next week."} for _ in range(3)],
        # Genuine 1:1 closer email
        {"direction": "outgoing", "subject": "Gold plan recap", "body_text": "Hey Tobias, you've built a solid base. Do Tuesday or Wednesday work?\nOn Mon wrote:\nold quote"},
    ]
    kept = filter_manual_closer_emails(emails)
    assert len(kept) == 1
    assert "old quote" not in kept[0][1]
    stats = analyze_voice_samples(kept)
    assert stats["manual_count"] == 1
    assert stats["contractions_per_email"] >= 1.0
    assert stats["banned_hits"] == {}


def test_fathom_guard_rejects_empty_and_csm_calls():
    ok, reason = is_draftable_fathom_call({"opportunities": []}, "9 mins --- No Summary, Highlights, or Bookmarks")
    assert not ok and reason == "empty_or_short_fathom_summary"

    long_summary = "A" * 500
    ok, reason = is_draftable_fathom_call(
        {"opportunities": [{"status_type": "won"}]}, long_summary
    )
    assert not ok and reason == "existing_won_student_csm_call"

    csm_summary = "Clarify JR's next steps in the DEA program. Blockers: JR is blocked from the behavioral interview. " + ("x" * 400)
    ok, reason = is_draftable_fathom_call({"opportunities": [{"status_type": "active"}]}, csm_summary)
    assert not ok and reason == "csm_program_support_call"

    sales_summary = "## Meeting Purpose\nExplore career roadmap for a Power BI developer moving into Data Engineering. " + ("y" * 400)
    ok, reason = is_draftable_fathom_call({"opportunities": [{"status_type": "active"}]}, sales_summary)
    assert ok and reason is None


def test_money_parser_and_revenue_reconciliation():
    assert parse_money_to_cents("$200.00") == 20000
    assert parse_money_to_cents("$4,000.50") == 400050
    assert parse_money_to_cents(8640.0) == 864000
    assert parse_money_to_cents(None) is None

    rec = reconcile_revenue_records(
        close_won_count=1,
        close_won_value_cents=1200000,
        new_sales=[
            {
                "id": "s1",
                "custom.cf_eyLbGJm9DYY7cuJk2otnCxhUEzK9ayEARiE81xPG5uY": 8640.0,
                "custom.cf_vIanPjPEit6ssajmWkcprF2V1nO1itfes8hOSnjmhfT": 12000.0,
                "custom.cf_Z3ONKlVKtvaoA9X93OiwyZSoWKCjp5bhUnAkpGrE2h0": "Paid in Full",
                "custom.cf_Lv5lSqLOZwLrNhe5M7kWx2mF8Ge2Z23aw5NUNhbXvVS": "u1",
                "custom.cf_v385AJ8HSgepKQ3rvqo4yOA3nn49eGqz39DOqojJG5M": "u2",
            },
            {
                "id": "s2",
                "custom.cf_eyLbGJm9DYY7cuJk2otnCxhUEzK9ayEARiE81xPG5uY": 1500.0,
                "custom.cf_vIanPjPEit6ssajmWkcprF2V1nO1itfes8hOSnjmhfT": 18000.0,
                "custom.cf_Z3ONKlVKtvaoA9X93OiwyZSoWKCjp5bhUnAkpGrE2h0": "Paid Deposit",
            },
        ],
        deposits=[{
            "id": "d1",
            "custom.cf_OBL5BwJdyQLit42IqgV6Owt3nPnWfSz7R1ze73nobtG": 200,
            "custom.cf_7lUQ1Gejyg7Qy4DtWURpl9fqjnSBisSyXHkUPNz7d1r": "u1",
            "custom.cf_2EhwTenPM15GQ3FhIyqCj4ZljlBNI90dScVTabC6j95": "u1",
        }],
        payments=[{"custom.cf_qHMha0gS4X0bvQb44tYlvZFvIiORNuH1UQyq5I4PIQm": "$200.00"}],
    )
    assert rec["new_sale_cash_cents"] == 1014000
    assert rec["deposit_cash_cents"] == 20000
    assert rec["payment_tx_cents"] == 20000
    assert "pif_cash_below_contract:s1:864000<1200000" in rec["anomalies"]
    assert "deposit_logged_as_new_sale:s2" in rec["anomalies"]
    assert "self_set_deposit:d1" in rec["anomalies"]
    assert "won_vs_new_sale_count_mismatch:1!=2" in rec["anomalies"]


async def test_rep_agent_includes_lead_custom_fields_and_context_matching(deps):
    deps.close.leads["lead_1"]["custom"] = {"Avatar": "Data Analyst", "Visa Status": "H1B"}
    deps.close.activities["lead_1"] = [{
        "_type": "CustomActivity",
        "custom_activity_type_id": "actitype_2bBGxk2qNSjDtfe4wTCDzr",
        "custom.cf_v8KO9e9P1dPh5b7gMyQCOuLhOlOCHjFdjmg4ZXwFYJB": "Prospect struggles with sql and python interviews.",
    }]
    await rep_agent.draft_message(
        deps, lead_id="lead_1", rep_slug="alex_rivera", channel="email", purpose="manual"
    )
    prompt_user = deps.llm.calls[-1]["user"]
    assert "H1B" in prompt_user and "Data Analyst" in prompt_user
    assert "sql and python" in prompt_user

    picks = await pick_resources(deps, "lead_1", [], None, context_text="struggles with sql and data modeling")
    assert len(picks) == 2


async def test_self_set_deal_clears_duplicate_setter_split(deps):
    item = await record_deal_event(
        deps, lead_id="lead_1", rep_slug="alex_rivera", event_type="closed_won",
        amount_cents=600000, setter_slug="alex_rivera",
    )
    assert item.payload_json["setter_slug"] is None
    assert item.payload_json["preview"]["setter_payout_cents"] == 0


def test_personalized_greeting_blasts_and_duplicate_fathom_are_deduped():
    blasts = [
        {"direction": "outgoing", "subject": "hi", "body_text": f"Hello {name},\nNegotiating up on a solid offer and planning to keep building skills long-term."}
        for name in ("Paul", "Leo", "Varun", "")
    ]
    assert filter_manual_closer_emails(blasts) == []

    dup_fathom = [
        {"id": "a1", "custom.cf_v8KO9e9P1dPh5b7gMyQCOuLhOlOCHjFdjmg4ZXwFYJB": "Short https://fathom.video/share/abc123"},
        {"id": "a2", "custom.cf_v8KO9e9P1dPh5b7gMyQCOuLhOlOCHjFdjmg4ZXwFYJB": "Much longer rich markdown summary https://fathom.video/share/abc123"},
    ]
    deduped = dedupe_fathom_activities(dup_fathom)
    assert len(deduped) == 1 and deduped[0]["id"] == "a2"


def test_deepseek_auto_routing():
    s = Settings(_env_file=None, llm_api_key="", deepseek_api_key="sk-test")
    assert s.uses_deepseek and s.active_llm_key == "sk-test"
    assert resolve_model(s, "gpt-4.1-mini") == DEEPSEEK_DEFAULT_MODEL
    assert resolve_model(s, "deepseek-reasoner") == "deepseek-reasoner"
