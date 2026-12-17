"""Strictly read-only Close CRM workflows for DEA:
1. Pipeline & inbox audit (top-level custom.cf_* + targeted Strategy Call lookup).
2. Closer voice extraction (filtered for templates, sequences, transactional & blast noise).
3. Fathom post-call inspection (direct from Close Fathom Call custom activities; skips CSM/empty).
4. EOD & commission reconciliation (reconciles Close WON vs 7) New Sale vs 13) New Deposit vs Payment Tx).
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from set_sails.integrations.close_client import HttpCloseClient, parse_dt
from set_sails.workflows.revenue import parse_money_to_cents

# Real DEA Close IDs (verified live 2026-12-16)
STAT_FUTURE_10D = "stat_IqxREFCr9I6sFea6WF2EXkoaXSAzJaZBXaXlSswgFep"
STAT_DEPOSIT = "stat_pEHv6p241EzEOWn0DWIiLE72vQx8vnNl00U1tO90RLS"
STAT_FARM_1M = "stat_Wp3EQ1L6LDamQlp63EFVkhUNlPIsssiTm8HgUND7P3P"
STAT_WON = "stat_WHTBGASuEtRJPInablJa9lgIyCS6SoD1lbrXdCeieUj"

ACT_STRATEGY_CALL = "actitype_2VcSfZQX6FeIL8kkxy48C2"
ACT_FATHOM_CALL = "actitype_2bBGxk2qNSjDtfe4wTCDzr"
ACT_SETTER_HANDOFF = "actitype_1Bj6EF9JEfT7CYg1AtaWXP"
ACT_NEW_SALE = "actitype_3E85vFq3a06LlEzXT2N1kS"
ACT_NEW_SALE_CPP = "actitype_0FNk72Q8eSYX2MVd4A2UFx"
ACT_ADDL_CASH = "actitype_3bvm3ENPUG8NT0owMJ6XDH"
ACT_NEW_DEPOSIT = "actitype_1HXYl1QAkZesVy3La8fY6z"
ACT_PAYMENT_TX = "actitype_6n2drkxKiwj4uUvu53pMUe"
ACT_REFUND_DEC = "actitype_2nUbKYaRQAH95TSqfFWvRQ"

AUTO_SUBJECT_RE = re.compile(
    r"(?i)(new task assigned|card application|reminder:|invitation:|accepted:|declined:|"
    r"canceled:|docusign|whop|receipt|invoice|calendly)"
)
BANNED_PHRASES = (
    "just following up", "checking in", "circling back", "touching base",
    "hope this finds you", "is this worth a chat", "—",
)
CSM_HINT_RE = re.compile(
    r"(?i)(onboarding|your csm|in the dea program|blocked from the behavioral|check-in with coach)"
)


def is_automated_email(email: dict) -> bool:
    if email.get("template_id") or email.get("sequence_subscription_id"):
        return True
    return bool(AUTO_SUBJECT_RE.search(email.get("subject") or ""))


def strip_quoted_reply(body_text: str) -> str:
    return re.split(r"\nOn .* wrote:\n|\nFrom: |\n> ", (body_text or "").strip())[0].strip()


GREETING_LINE_RE = re.compile(r"^(?:hi|hey|hello)\b[^\n]*\n+", re.IGNORECASE)
FATHOM_URL_RE = re.compile(r"https://fathom\.video/share/[A-Za-z0-9_-]+")


def _blast_fingerprint(text: str) -> str:
    """Strip personalized first greeting line so 'Hello Paul, ...' and 'Hello Leo, ...' dedupe."""
    body = GREETING_LINE_RE.sub("", text.strip(), count=1)
    return re.sub(r"\s+", " ", body[:120].lower())


def filter_manual_closer_emails(emails: list[dict], max_duplicate_blast: int = 2) -> list[tuple[dict, str]]:
    """Keep genuine 1:1 human-written outgoing emails; drop templates, transactional syncs, and blasts."""
    candidates: list[tuple[dict, str, str]] = []
    sigs: Counter[str] = Counter()
    for e in emails:
        if e.get("direction") != "outgoing" or is_automated_email(e):
            continue
        clean = strip_quoted_reply(e.get("body_text") or "")
        if len(clean) < 25:
            continue
        sig = _blast_fingerprint(clean)
        sigs[sig] += 1
        candidates.append((e, clean, sig))
    return [(e, clean) for e, clean, sig in candidates if sigs[sig] <= max_duplicate_blast]


def dedupe_fathom_activities(acts: list[dict]) -> list[dict]:
    """Close often stores two Fathom Call activities per recording (markdown + plain text). Keep richest one."""
    by_key: dict[str, dict] = {}
    for a in acts:
        summary = a.get("custom.cf_v8KO9e9P1dPh5b7gMyQCOuLhOlOCHjFdjmg4ZXwFYJB") or ""
        fid = a.get("custom.cf_7EQ4NbImGdxDOQNwHVneg8JIjZj7wxprE3tMGhtwDOD")
        if not fid:
            m = FATHOM_URL_RE.search(summary)
            fid = m.group(0) if m else a.get("id")
        prev = by_key.get(str(fid))
        if prev is None or len(summary) > len(prev.get("custom.cf_v8KO9e9P1dPh5b7gMyQCOuLhOlOCHjFdjmg4ZXwFYJB") or ""):
            by_key[str(fid)] = a
    return list(by_key.values())


def is_draftable_fathom_call(lead: dict, summary: str) -> tuple[bool, str | None]:
    """Reject short/empty summaries and existing-student CSM calls before drafting sales recaps."""
    if len(summary.strip()) < 400 or "No Summary, Highlights, or Bookmarks" in summary:
        return False, "empty_or_short_fathom_summary"
    opps = lead.get("opportunities") or []
    if opps and all(o.get("status_type") == "won" for o in opps):
        return False, "existing_won_student_csm_call"
    if CSM_HINT_RE.search(summary[:500]):
        return False, "csm_program_support_call"
    return True, None


def analyze_voice_samples(manual_emails: list[tuple[dict, str]]) -> dict:
    wc: list[int] = []
    you_c = i_c = contr_c = 0
    banned: Counter[str] = Counter()
    for _, clean in manual_emails:
        words = re.findall(r"[A-Za-z']+", clean)
        wc.append(len(words))
        low = clean.lower()
        for b in BANNED_PHRASES:
            if b in low:
                banned[b] += 1
        you_c += len(re.findall(r"\b(you|your|you're|you'll|you've)\b", low))
        i_c += len(re.findall(r"\b(i|i'm|i'll|i've|we|we're|our|my)\b", low))
        contr_c += len(re.findall(r"\b\w+'(t|m|re|ve|ll|d|s)\b", low))
    n = max(len(wc), 1)
    return {
        "manual_count": len(wc),
        "avg_words": round(sum(wc) / n, 1),
        "you_to_i_we": round(you_c / max(i_c, 1), 2),
        "contractions_per_email": round(contr_c / n, 1),
        "banned_hits": dict(banned),
    }


def reconcile_revenue_records(
    *,
    close_won_count: int,
    close_won_value_cents: int,
    new_sales: list[dict],
    deposits: list[dict],
    payments: list[dict],
) -> dict:
    """Reconcile Close WON metrics against custom revenue activities and flag data anomalies."""
    anomalies: list[str] = []
    sale_cash_cents = 0
    sale_contract_cents = 0
    for s in new_sales:
        cash = parse_money_to_cents(s.get("custom.cf_eyLbGJm9DYY7cuJk2otnCxhUEzK9ayEARiE81xPG5uY"))
        val = parse_money_to_cents(s.get("custom.cf_vIanPjPEit6ssajmWkcprF2V1nO1itfes8hOSnjmhfT"))
        ptype = s.get("custom.cf_Z3ONKlVKtvaoA9X93OiwyZSoWKCjp5bhUnAkpGrE2h0")
        closer = s.get("custom.cf_Lv5lSqLOZwLrNhe5M7kWx2mF8Ge2Z23aw5NUNhbXvVS")
        setter = s.get("custom.cf_v385AJ8HSgepKQ3rvqo4yOA3nn49eGqz39DOqojJG5M")
        if cash is None or val is None:
            anomalies.append(f"incomplete_new_sale:{s.get('id')}")
        else:
            sale_cash_cents += cash
            sale_contract_cents += val
            if ptype == "Paid Deposit":
                anomalies.append(f"deposit_logged_as_new_sale:{s.get('id')}")
            elif ptype == "Paid in Full" and cash < val:
                anomalies.append(f"pif_cash_below_contract:{s.get('id')}:{cash}<{val}")
        if closer and setter and closer == setter:
            anomalies.append(f"self_set_sale:{s.get('id')}")

    dep_cash_cents = 0
    for d in deposits:
        cash = parse_money_to_cents(d.get("custom.cf_OBL5BwJdyQLit42IqgV6Owt3nPnWfSz7R1ze73nobtG"))
        closer = d.get("custom.cf_7lUQ1Gejyg7Qy4DtWURpl9fqjnSBisSyXHkUPNz7d1r")
        setter = d.get("custom.cf_2EhwTenPM15GQ3FhIyqCj4ZljlBNI90dScVTabC6j95")
        if cash:
            dep_cash_cents += cash
        if closer and setter and closer == setter:
            anomalies.append(f"self_set_deposit:{d.get('id')}")

    payment_cents = sum(
        parse_money_to_cents(p.get("custom.cf_qHMha0gS4X0bvQb44tYlvZFvIiORNuH1UQyq5I4PIQm")) or 0
        for p in payments
    )
    if close_won_count != len(new_sales):
        anomalies.append(f"won_vs_new_sale_count_mismatch:{close_won_count}!={len(new_sales)}")

    return {
        "close_won_count": close_won_count,
        "close_won_value_cents": close_won_value_cents,
        "new_sale_count": len(new_sales),
        "new_sale_contract_cents": sale_contract_cents,
        "new_sale_cash_cents": sale_cash_cents,
        "deposit_count": len(deposits),
        "deposit_cash_cents": dep_cash_cents,
        "payment_tx_count": len(payments),
        "payment_tx_cents": payment_cents,
        "anomalies": anomalies,
    }


async def audit_stage_read_only(
    client: HttpCloseClient, status_id: str, *, stale_days: int = 3, limit: int = 15,
    now: datetime | None = None,
) -> list[dict]:
    """Read-only pipeline hygiene audit using top-level custom.cf_* and targeted activity queries."""
    import asyncio

    now = now or datetime.now(timezone.utc)
    opps = await client.list_opportunities(status_id=status_id, limit=limit)
    sem = asyncio.Semaphore(5)
    lead_cache: dict[str, tuple[dict, list[dict], list[dict]]] = {}

    async def _fetch_lead_bundle(lead_id: str) -> tuple[dict, list[dict], list[dict]]:
        if lead_id in lead_cache:
            return lead_cache[lead_id]
        async with sem:
            if lead_id in lead_cache:
                return lead_cache[lead_id]
            lead, strat, acts = await asyncio.gather(
                client.get_lead(lead_id),
                client.list_custom_activities(lead_id, ACT_STRATEGY_CALL, limit=1),
                client.list_recent_activities(lead_id, limit=20),
            )
            lead_cache[lead_id] = (lead, strat, acts)
            return lead, strat, acts

    unique_leads = list(dict.fromkeys(opp["lead_id"] for opp in opps))
    await asyncio.gather(*(_fetch_lead_bundle(lid) for lid in unique_leads))

    findings: list[dict] = []
    for opp in opps:
        lead_id = opp["lead_id"]
        lead, strat, acts = lead_cache[lead_id]
        issues: list[str] = []
        exp_close = lead.get("custom.cf_yCSjF3Z5C9FYnP09PUIUnFy62jcsJwOlkAhgdraVnaw")
        if not exp_close:
            issues.append("missing_expected_close_date")
        else:
            try:
                if datetime.fromisoformat(str(exp_close)).date() < now.date():
                    issues.append(f"past_due_expected_close:{exp_close}")
            except ValueError:
                issues.append(f"invalid_expected_close:{exp_close}")
        if not strat:
            issues.append("missing_strategy_call_log")
        comms = [a for a in acts if a.get("_type") in ("Email", "SMS", "Call")]
        last_out = next((a for a in comms if a.get("direction") in ("outgoing", "outbound")), None)
        if last_out is None:
            issues.append("no_recent_outbound")
        else:
            age_d = (now - parse_dt(last_out["date_created"])).total_seconds() / 86400
            if age_d > stale_days:
                issues.append(f"stale_outbound:{age_d:.1f}d")
        msgs = [a for a in acts if a.get("_type") in ("Email", "SMS")]
        if msgs and msgs[0].get("direction") in ("incoming", "inbound"):
            age_h = (now - parse_dt(msgs[0]["date_created"])).total_seconds() / 3600
            issues.append(f"unanswered_inbound_{msgs[0]['_type']}:{age_h:.1f}h")
        if issues:
            findings.append({
                "opp_id": opp["id"], "lead_id": lead_id, "lead_name": lead.get("display_name"),
                "owner_id": opp.get("user_id"), "value_cents": opp.get("value"), "issues": issues,
            })
    return findings
