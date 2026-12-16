# Set Sails Platform — Deep Implementation Specification

This document is the complete engineering handoff for implementing the **Set Sails Platform** in `/home/user/code/set_sails`. Follow every schema, invariant, endpoint, and acceptance test below without inventing parallel state stores or extra abstractions.

---

## 1. Non-Negotiable Architectural Invariants

0. **Scope boundary (Closers only):** Setters handle CRM setup before the call; CSMs handle delivery after the sale. This system owns the **closer's stretch** from Strategy Call through Closed-Won and next-day onboarding handoff. Do **not** build automated SaaS account provisioning (Close, Slack, Calendly, Fathom accounts are created by an admin).
1. **Close CRM is the live source of truth** for Leads, Contacts, Opportunities, Meetings, and email history. Never mirror mutable Close records into Git or onto disk.
2. **Git (`workspace/`) holds static human-edited config only**: rep roster, managers, voice guides, skill example guides, resource matrix, workflow rules, and commission rules. The runtime server **never writes to Git**.
3. **One shared worker process** handles all reps. Load `workspace/reps/<slug>/voice.md` and Close `user_id` per job; never spawn separate processes per salesperson.
4. **Model tiering:** Use a cheaper, faster model (`LLM_MODEL_CLOSER`) for Call Card extraction and closer drafts, and a stronger model (`LLM_MODEL_PM`) for weekly feedback synthesis and the CEO brief.
5. **Single draft and approval surface:** Drafted emails/SMS live in `approval_items` (SQLite) only. Write and send via Close API **only after** Slack or MCP approval. Never pre-create Close `draft` emails.
6. **Single follow-up cadence:** Agent-drafted touches own all active deal follow-ups. Never enroll active leads in Close Sequences.
7. **Zero double-approval & role separation:** Rep-confirmed call outcomes (`No-Show`, `Cancelled`, `Rescheduled`, `Happened`) apply to Close immediately. The approval queue gates **only**: outbound sends (`send_email`, `send_sms` — approved by the owning rep) and revenue events (`log_deposit`, `log_closed_won`, `log_clawback` — approved by a manager in `roster.yaml`, never self-approved by a rep).
8. **Append-only commission ledger:** Compute payout **once** when a `Deposit` or `Closed Won` approval is accepted. Write one immutable row to `commission_payouts` with a snapshot of the rule applied. Refunds or chargebacks append a negative `clawback` row referencing `parent_payout_id`; never mutate or recompute historical rows.
9. **Fathom grace window & race safety:** Wait `meeting.ends_at + 25 minutes` before prompting a rep for a missing call. Check both Fathom webhooks and Fathom links/summaries already synced onto the Close lead (matched by calendar attendee email). If a recording arrives late, cancel/update any open Slack status prompt.
10. **Draft-only pilot switch:** When `PILOT_DRAFT_ONLY=true` (or for a rep marked `pilot_draft_only: true` in `roster.yaml`), approval cards run end-to-end and record ratings/feedback, but outbound Close sends are blocked.
11. **Clean test fakes over runtime mock flags:** Inject fake `CloseClient`, `FathomClient`, and `LLMClient` implementations in `pytest` rather than scattering `MOCK_MODE` branches across production code.

---

## 2. Repository Layout & Dependencies

```text
/home/user/code/set_sails/
├── pyproject.toml
├── .env.example
├── workspace/
│   ├── playbooks/
│   │   ├── workflows.yaml
│   │   └── commissions.yaml
│   ├── skills/
│   │   ├── resource_picking.md    # Few-shot examples for matching resources
│   │   └── message_writing.md     # Style rules & real closer examples (no AI tells)
│   ├── resources/
│   │   └── matrix.yaml
│   └── reps/
│       ├── roster.yaml
│       └── _template/
│           └── voice.md
├── data/
│   └── set_sails.db                # Gitignored SQLite database (WAL mode)
├── src/
│   └── set_sails/
│       ├── __init__.py
│       ├── config.py
│       ├── main.py                # FastAPI app + lifespan + webhook routes
│       ├── scheduler.py           # Async polling loop over scheduled_jobs table
│       ├── db/
│       │   ├── __init__.py
│       │   ├── session.py
│       │   └── models.py
│       ├── schemas/
│       │   ├── __init__.py
│       │   ├── call_card.py
│       │   ├── approvals.py
│       │   ├── webhooks.py
│       │   └── reports.py
│       ├── integrations/
│       │   ├── __init__.py
│       │   ├── close_client.py
│       │   ├── fathom_client.py
│       │   ├── llm_client.py
│       │   └── slack_app.py
│       ├── compaction/
│       │   ├── __init__.py
│       │   └── pipeline.py
│       ├── workflows/
│       │   ├── __init__.py
│       │   ├── post_call.py
│       │   ├── no_show.py
│       │   ├── resource_matcher.py
│       │   ├── revenue.py
│       │   ├── voice_learning.py
│       │   └── reporting.py
│       ├── agents/
│       │   ├── __init__.py
│       │   ├── rep_agent.py
│       │   └── pm_agent.py
│       ├── approvals/
│       │   ├── __init__.py
│       │   └── queue.py
│       └── mcp_server/
│           ├── __init__.py
│           └── server.py
└── tests/
    ├── conftest.py
    ├── test_phase1_foundation.py
    ├── test_phase2_post_call_and_approvals.py
    ├── test_phase3_workflows_and_commissions.py
    └── test_phase4_reporting_and_mcp.py
```

### `pyproject.toml`
- Python `>=3.11`
- Core dependencies:
  - `fastapi>=0.115`, `uvicorn[standard]>=0.32`
  - `sqlalchemy>=2.0`, `aiosqlite>=0.20`
  - `pydantic>=2.9`, `pydantic-settings>=2.6`
  - `httpx>=0.27`, `pyyaml>=6.0`
  - `slack-bolt>=1.21`, `slack-sdk>=3.33`
  - `mcp>=1.2`
  - `openai>=1.55` (or `anthropic>=0.40`; abstract behind `llm_client.py` with provider switch)
- Dev dependencies: `pytest>=8.3`, `pytest-asyncio>=0.24`, `respx>=0.21`

### `.env.example`
```dotenv
DATABASE_URL=sqlite+aiosqlite:///./data/set_sails.db
WORKSPACE_DIR=./workspace

# Close CRM
CLOSE_API_KEY=
CLOSE_ORG_ID=
CLOSE_WEBHOOK_SECRET=

# Fathom
FATHOM_API_KEY=
FATHOM_WEBHOOK_SECRET=whsec_

# Slack
SLACK_BOT_TOKEN=xoxb-
SLACK_SIGNING_SECRET=
SLACK_APP_TOKEN=xapp-
SLACK_CEO_CHANNEL_ID=
SLACK_PM_CHANNEL_ID=

# LLM (Tiered Models)
LLM_PROVIDER=openai          # openai | anthropic
LLM_MODEL_CLOSER=gpt-4.1-mini
LLM_MODEL_PM=gpt-4.1
LLM_API_KEY=

# Rollout Guard
PILOT_DRAFT_ONLY=true        # Blocks live outbound Close sends during pilot
```

---

## 3. Git Configuration Schemas (`workspace/`)

### 3.1 `workspace/reps/roster.yaml`
Maps every salesperson and manager across Close, Slack, and their voice file. Only `managers` may approve `log_deposit`, `log_closed_won`, and `log_clawback`.
```yaml
managers:
  - slug: jordan_pm
    name: Jordan Lee
    slack_user_id: U09999999

reps:
  - slug: alex_rivera
    name: Alex Rivera
    email: alex@company.com
    close_user_id: user_abc123
    slack_user_id: U01234567
    timezone: America/New_York
    eod_hour_local: 17
    voice_file: reps/alex_rivera/voice.md
    pilot_draft_only: true
    active: true
```

### 3.2 `workspace/reps/_template/voice.md` & `workspace/skills/`
```markdown
# Rep Voice Guide: {{Rep Name}}

## Tone & Cadence
- Direct, warm, peer-to-peer. Short paragraphs (1-2 sentences).
- Reference one concrete pain, goal, and the package discussed on the call.
- Never use em-dashes, overly formal transitions, or AI filler.

## Signature Phrases
- "Quick recap from our chat today."
- "Worth a quick 10-min look Thursday?"

## Banned Phrases & Tells
- Em-dashes ("—"), "Just checking in", "Bumping this to the top of your inbox", "Hope this finds you well", "Delve", "Tailored"

## Sign-off
- Best,
  {{First Name}}
```
Also maintain two human-edited few-shot guides in `workspace/skills/`:
- `resource_picking.md`: 5-8 real examples mapping `(prospect pains, goals, call stage)` -> best asset from `matrix.yaml` and why.
- `message_writing.md`: 5-8 real approved closer emails/texts showing natural phrasing, package/pricing recaps, and zero AI tells.

### 3.3 `workspace/playbooks/workflows.yaml`
```yaml
post_call:
  fathom_grace_minutes: 25
  meeting_poll_interval_seconds: 120
  prompt_expiry_hours: 12

no_show:
  # Always preserves real Close Opportunity stage and writes bucket + date fields.
  buckets:
    booked_warmup:
      code: booked_followup_warmup
      # Sends tailored Resource Matrix touches before a scheduled follow-up call
      touch_offsets_hours_before_call: [48, 4]
    ten_day:
      code: 10_day_future_close
      duration_days: 10
      touch_offsets_days: [0, 3, 7]
    one_month:
      code: 1_month_close
      duration_days: 30
      touch_offsets_days: [0, 10, 21]
    three_month:
      code: 3_month_close
      duration_days: 90
      touch_offsets_days: [0, 3, 6, 12, 21, 35, 55, 75]

deposit:
  create_next_day_onboarding_task: true
  onboarding_task_text: "Call prospect about onboarding"
  remind_closer_in_slack: true

close_custom_fields:
  follow_up_bucket: cf_follow_up_bucket
  follow_up_date: cf_follow_up_date
  no_show_count: cf_no_show_count

close_custom_activity_types:
  strategy_call: actitype_strategy
  no_show: actitype_noshow
  cancellation: actitype_cancel
  deposit: actitype_deposit

reporting:
  ceo_brief_hour_utc: 23
```

### 3.4 `workspace/playbooks/commissions.yaml`
```yaml
version: "2026-01"
currency: USD
rules:
  deposit:
    rate_percent: 5.0
    payout_status: pending_full_close
  closed_won:
    tiers:
      - min_cents: 0
        max_cents: 500000        # $5,000
        rate_percent: 10.0
      - min_cents: 500001
        max_cents: 1500000       # $15,000
        rate_percent: 12.0
      - min_cents: 1500001
        max_cents: null
        rate_percent: 15.0
    setter_split_percent: 2.0    # Deducted or additive per company policy
    split_mode: additive
```

### 3.5 `workspace/resources/matrix.yaml`
```yaml
resources:
  - id: res_roi_calc
    title: "3-Minute ROI Breakdown (Loom)"
    url: "https://loom.com/share/example-roi"
    format: video
    pain_tags: ["price", "budget", "roi", "justification"]
    goal_tags: ["scale_revenue", "predictable_pipeline"]
    stage_fit: ["strategy_call", "10_day_future_close", "1_month_close"]
    pitch_angle: "Shows exact payback period in under 60 days."
  - id: res_case_agency
    title: "How Apex Scaled to $120k/mo"
    url: "https://company.com/cases/apex"
    format: case_study
    pain_tags: ["lead_quality", "inconsistent_closing", "founder_led_sales"]
    goal_tags: ["delegate_sales", "higher_show_rate"]
    stage_fit: ["10_day_future_close", "1_month_close"]
    pitch_angle: "Direct parallel for teams moving off founder-only closing."
```

---

## 4. Database Schema (`src/set_sails/db/models.py`)

Use SQLite in WAL mode (`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`) with SQLAlchemy 2.0 `DeclarativeBase`. All timestamps are timezone-aware UTC ISO-8601 (`DateTime(timezone=True)`). All monetary values are integers in **cents**.

### 4.1 `call_cards`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `String(36)` | PK (UUID4) | |
| `lead_id` | `String(64)` | Indexed, NOT NULL | Close `lead_...` |
| `meeting_id` | `String(64)` | Indexed, NULL | Close `acti_...` if matched |
| `fathom_recording_id` | `String(64)` | UNIQUE, NOT NULL | Prevents duplicate compaction |
| `rep_slug` | `String(64)` | Indexed, NOT NULL | |
| `call_type` | `String(32)` | NOT NULL | `strategy_call`, `follow_up`, `closing`, `other` |
| `outcome` | `String(32)` | NOT NULL | `completed`, `deposit`, `closed_won`, `lost`, `follow_up_needed` |
| `fathom_url` | `String(512)` | NOT NULL | Link to full recording/transcript in Fathom |
| `card_json` | `JSON` | NOT NULL | Full validated `CallCard` payload |
| `created_at` | `DateTime` | NOT NULL | |

### 4.2 `approval_items`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `String(36)` | PK (UUID4) | |
| `idempotency_key` | `String(128)` | UNIQUE, NOT NULL | e.g. `email:{lead_id}:{trigger_id}` |
| `action_type` | `String(32)` | NOT NULL | `send_email`, `send_sms`, `log_deposit`, `log_closed_won`, `log_clawback` |
| `approver_role` | `String(16)` | NOT NULL | `rep` (outbound sends) or `manager` (revenue/commissions) |
| `rep_slug` | `String(64)` | Indexed, NOT NULL | |
| `lead_id` | `String(64)` | Indexed, NULL | |
| `status` | `String(24)` | Indexed, NOT NULL | `pending`, `executing`, `approved`, `rejected`, `snoozed`, `failed`, `cancelled` |
| `summary` | `String(256)` | NOT NULL | 1-line human summary |
| `payload_json` | `JSON` | NOT NULL | Exact execution payload (subject, body, to, amount_cents, resource_id, etc.) |
| `original_text` | `Text` | NULL | Saved for `draft_diffs` if edited |
| `slack_channel` | `String(64)` | NULL | |
| `slack_ts` | `String(64)` | NULL | Message timestamp for updating card in place |
| `decided_by` | `String(64)` | NULL | Slack user ID or MCP actor |
| `decided_at` | `DateTime` | NULL | |
| `execution_result_json` | `JSON` | NULL | Close API response or payout ID |
| `error_message` | `Text` | NULL | |
| `snooze_until` | `DateTime` | NULL | |
| `created_at` | `DateTime` | NOT NULL | |

### 4.3 `scheduled_jobs`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `String(36)` | PK (UUID4) | |
| `dedupe_key` | `String(128)` | UNIQUE, NOT NULL | e.g. `post_call:{meeting_id}` or `touch:{lead_id}:{bucket}:{idx}` |
| `job_type` | `String(32)` | Indexed, NOT NULL | `post_call_check`, `followup_touch`, `bucket_escalate`, `rep_eod`, `ceo_brief`, `weekly_voice_diff` |
| `run_at` | `DateTime` | Indexed, NOT NULL | |
| `status` | `String(24)` | Indexed, NOT NULL | `pending`, `running`, `completed`, `cancelled`, `failed` |
| `payload_json` | `JSON` | NOT NULL | |
| `attempts` | `Integer` | Default 0 | Max 3 with exponential backoff |
| `last_error` | `Text` | NULL | |
| `created_at` | `DateTime` | NOT NULL | |

### 4.4 `commission_payouts` (Append-Only Ledger)
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `String(36)` | PK (UUID4) | |
| `approval_item_id` | `String(36)` | UNIQUE, FK -> `approval_items.id` | 1 ledger entry per approved event |
| `parent_payout_id` | `String(36)` | FK -> `commission_payouts.id`, NULL | Set on `clawback` rows referencing original payout |
| `lead_id` | `String(64)` | Indexed, NOT NULL | |
| `opportunity_id` | `String(64)` | Indexed, NULL | |
| `rep_slug` | `String(64)` | Indexed, NOT NULL | |
| `event_type` | `String(24)` | NOT NULL | `deposit`, `closed_won`, `clawback` |
| `deal_amount_cents` | `Integer` | NOT NULL | Negative for `clawback` |
| `rate_percent` | `Float` | NOT NULL | |
| `payout_cents` | `Integer` | NOT NULL | Computed once (`round(deal_amount_cents * rate_percent / 100)`); negative for `clawback` |
| `setter_slug` | `String(64)` | NULL | |
| `setter_payout_cents` | `Integer` | Default 0 | |
| `payout_status` | `String(32)` | NOT NULL | `pending_full_close`, `approved_for_payroll`, `paid`, `clawed_back` |
| `rule_snapshot_json` | `JSON` | NOT NULL | Exact `commissions.yaml` version & tier used |
| `created_at` | `DateTime` | NOT NULL | |

### 4.5 `sent_resources`, `draft_diffs` & `feedback_events`
- `sent_resources`: `id` (UUID4 PK), `lead_id` (Indexed, NOT NULL), `resource_id` (NOT NULL), `sent_at` (DateTime). UNIQUE `(lead_id, resource_id)`. Replaces storing a growing list in a Close custom field.
- `draft_diffs`: `id` (UUID4 PK), `rep_slug` (Indexed, NOT NULL), `approval_item_id` (NOT NULL), `original_text` (Text), `approved_text` (Text), `processed_at` (DateTime, NULL), `created_at` (DateTime). Weekly job summarizes unprocessed diffs and DMs the rep a Markdown snippet to paste into `voice.md` (the server never writes to Git).
- `feedback_events`: `id` (UUID4 PK), `rep_slug` (Indexed), `approval_item_id` (NULL), `rating` (`good` | `bad`), `reason_tag` (`wrong_resource` | `bad_tone` | `wrong_numbers` | `missing_reference` | `bad_eod` | `other`), `comment` (Text, NULL), `scope_suggestion` (`rep_voice` | `global_skill`, NULL), `created_at` (DateTime). Weekly PM job rolls these up into a report for leadership so a human ships updates to `voice.md` or `workspace/skills/`.

### 4.6 `eod_reports` & `webhook_events`
- `eod_reports`: `id`, `report_date` (`YYYY-MM-DD`, indexed), `rep_slug` (`NULL` for CEO brief), `report_type` (`rep_eod` | `ceo_brief`), `status` (`generated` | `sent`), `metrics_json`, `notes_text`, `slack_ts`, `created_at`. Unique `(report_date, rep_slug, report_type)`. Stored in SQLite and Slack only (never as a Close Custom Activity).
- `webhook_events`: `provider` (`close` | `fathom`), `event_id` (PK with provider), `received_at`. Prevents duplicate processing on webhook retries.

---

## 5. External Integrations & Security

### 5.1 Close CRM (`src/set_sails/integrations/close_client.py`)
- **Base URL:** `https://api.close.com/api/v1`
- **Auth:** HTTP Basic Auth with `username = CLOSE_API_KEY`, `password = ""`.
- **Required Methods (Protocol `CloseClient` + `HttpCloseClient`; inject `FakeCloseClient` in tests):**
  1. `get_lead(lead_id: str) -> dict` (`GET /lead/{lead_id}/`)
  2. `update_lead_custom_fields(lead_id: str, fields: dict) -> dict` (`PUT /lead/{lead_id}/`)
  3. `list_meetings(starts_after: datetime, ends_before: datetime | None = None, lead_id: str | None = None) -> list[dict]` (`GET /activity/meeting/`)
  4. `list_recent_activities(lead_id: str, limit: int = 15) -> list[dict]` (`GET /activity/?lead_id={lead_id}&_limit={limit}`)
  5. `create_note(lead_id: str, note: str) -> dict` (`POST /activity/note/`)
  6. `send_email(lead_id: str, contact_id: str | None, to: list[str], subject: str, body_text: str, sender: str | None = None) -> dict` (`POST /activity/email/` with `status="outbox"`)
  7. `send_sms(lead_id: str, contact_id: str | None, local_phone: str | None, remote_phone: str, text: str) -> dict` (`POST /activity/sms/` with `status="outbox"`)
  8. `create_custom_activity(lead_id: str, custom_activity_type_id: str, fields: dict) -> dict` (`POST /custom_activity/`)
  9. `update_opportunity(opportunity_id: str, status_id: str | None = None, value_cents: int | None = None, note: str | None = None) -> dict` (`PUT /opportunity/{opportunity_id}/`)
  10. `create_task(lead_id: str, assigned_to: str, text: str, due_date: str) -> dict` (`POST /task/`)
  11. `get_activity_report(org_id: str, date_start: str, date_end: str) -> dict` (`GET /report/activity/{org_id}/?date_start=...&date_end=...`)
- **Webhook Verification:**
  ```python
  def verify_close_webhook(secret: str, timestamp: str, raw_body: bytes, sig_hash: str) -> bool:
      expected = hmac.new(
          bytes.fromhex(secret),
          timestamp.encode("utf-8") + raw_body,
          hashlib.sha256,
      ).hexdigest()
      return hmac.compare_digest(expected, sig_hash)
  ```
  Headers: `close-sig-timestamp`, `close-sig-hash`.
- **Rate Limits:** Retry HTTP `429` and `5xx` up to 3 times honoring `Retry-After`.

### 5.2 Fathom (`src/set_sails/integrations/fathom_client.py`)
- **Base URL:** `https://api.fathom.video/v1`, header `X-Api-Key: {FATHOM_API_KEY}`.
- **Standard Webhooks Verification:**
  - Secret format: `whsec_<base64_key>`. Strip `whsec_`, base64-decode to bytes.
  - Signed content: `f"{webhook_id}.{webhook_timestamp}.".encode() + raw_body`.
  - Compute HMAC-SHA256, base64-encode, compare against space-delimited `v1,<sig>` entries in `webhook-signature` header. Reject if `abs(now - int(webhook_timestamp)) > 300`.
- **Transcript Retention:** Do **not** write raw transcript JSON to disk; Fathom retains the full recording and transcript at `fathom_url`. Store only `fathom_recording_id`, `fathom_url`, and the compacted `CallCard` in SQLite.

### 5.3 Slack Bolt (`src/set_sails/integrations/slack_app.py`)
Run in Socket Mode (`SLACK_APP_TOKEN`) for dev or FastAPI Events route (`/slack/events`) for production.
- **Exact Action IDs:**
  - Post-Call Prompt: `call_outcome:no_show`, `call_outcome:cancelled`, `call_outcome:rescheduled`, `call_outcome:happened` (button `value` = JSON `{"meeting_id": "...", "lead_id": "...", "rep_slug": "..."}`).
  - Approval Queue Card: `approval:approve`, `approval:edit`, `approval:reject`, `approval:snooze`, `approval:flag_feedback` (button `value` = `approval_item.id`; flag opens quick modal with `reason_tag` dropdown + comment).
  - Edit Modal callback ID: `approval_edit_modal` (private_metadata = `approval_item.id`; plain_text_input for `subject` if email, multiline input for `body`).
  - Rep EOD Card: `eod:add_note` (optional; numbers are auto-derived from Close and never block the CEO brief).
- **In-Place Card Updates:** After any button click, call `chat.update` on `(slack_channel, slack_ts)` replacing buttons with a status context block (e.g., `✅ Approved by @alex at 14:22 UTC — Sent via Close`).

---

## 6. Core Workflows & Exact State Transitions

### 6.1 Post-Call Watcher (`src/set_sails/workflows/post_call.py`)
1. Every `meeting_poll_interval_seconds` (120s), fetch Close meetings ending within `[now - 2h, now + 1h]`.
2. For each meeting with an external attendee and matched `lead_id`, upsert `scheduled_jobs` with:
   - `dedupe_key = f"post_call:{meeting_id}"`
   - `job_type = "post_call_check"`
   - `run_at = meeting.ends_at + timedelta(minutes=25)`
3. **When `post_call_check` fires:**
   - Check DB: does a `call_cards` row exist for `meeting_id` (or same `lead_id` within `±90 min` of `meeting.ends_at`)?
   - Also check Close lead notes/activities for a `fathom.video` URL (fallback if native Fathom->Close sync beat our webhook).
   - **If Fathom exists:** Already handled (or fetch recording via Fathom API and run compaction). Mark job `completed`.
   - **If no Fathom exists:** DM rep in Slack with the 4 outcome buttons. Store `(slack_channel, slack_ts)` on the job's `payload_json`.
4. **When Fathom webhook arrives (`handle_fathom_recording`):**
   - Match `lead_id` by attendee email via Close (`GET /lead/?query=email:...`) or CRM match field in webhook.
   - Run LLM compaction -> insert `call_cards` row (storing `fathom_url`) -> post concise summary Note to Close.
   - **Race cancellation:** If a `post_call_check` job already sent a Slack "missed call?" prompt for this meeting, update that Slack message to `"🎥 Fathom recording arrived — prompt cancelled"` and mark job `completed`.
   - Check Close for a future `Meeting` on `lead_id` (`starts_at > now`).
   - Run `rep_agent.draft_post_call_followup(lead_id, call_card, next_call_booked)` -> enqueue `send_email` in `approval_items` (including `package_discussed` and `pricing_finances` in the recap) -> post Slack Approval Card.
   - **If `next_call_booked == True`:** Also schedule pre-call warmup touches (`booked_warmup` offsets in `workflows.yaml`) pulling fresh assets from `matrix.yaml` to maximize show rate.

### 6.2 No-Show & Follow-Up Escalation (`src/set_sails/workflows/no_show.py`)
Triggered immediately when rep clicks `call_outcome:no_show` (no second approval):
1. Log Close Custom Activity (`no_show`) on `lead_id`.
2. Read `cf_no_show_count` from Close Lead (default `0`), increment to `new_count`.
3. Cancel any older pending `followup_touch` or `bucket_escalate` jobs for `lead_id`.
4. **If `new_count == 1`:**
   - Bucket = `10_day_future_close`, `follow_up_date = today + 10 days`.
   - Update Close Lead custom fields (`cf_follow_up_bucket`, `cf_follow_up_date`, `cf_no_show_count`), preserving the real Close Opportunity stage.
   - Schedule `followup_touch` jobs at offsets `[0, 3, 7]` days (Day 0 runs immediately).
   - Schedule `bucket_escalate` job at `+10 days` (`dedupe_key = f"escalate:{lead_id}:1_month"`).
5. **If `new_count == 2` (or 10-day `bucket_escalate` fires with no booked call):**
   - Bucket = `1_month_close`, `follow_up_date = today + 30 days`.
   - Update Close Lead custom fields.
   - Schedule `followup_touch` jobs at offsets `[0, 10, 21]` days and `bucket_escalate` at `+30 days` (`dedupe_key = f"escalate:{lead_id}:3_month"`).
6. **If `new_count >= 3` (or 1-month `bucket_escalate` fires with no reply/booking):**
   - Bucket = `3_month_close`, `follow_up_date = today + 90 days`.
   - Update Close Lead custom fields and schedule `followup_touch` jobs from `workflows.yaml -> three_month`.
7. **Auto-cancel & inbound reply drafting:** On Close webhooks `activity.meeting.created` (future meeting) OR `activity.email.created` / `activity.sms.created` **where `data.direction == "incoming"`**, cancel all pending `followup_touch` and `bucket_escalate` jobs for `lead_id`. For inbound messages, run `rep_agent` to draft a contextual reply into `approval_items` (Slack approval required before sending).

### 6.3 Resource Matrix Matcher (`src/set_sails/workflows/resource_matcher.py`)
Deterministic pre-filter before calling LLM:
1. Load `workspace/resources/matrix.yaml`.
2. Query SQLite `sent_resources` for `lead_id` and exclude any already-sent `resource_id`.
3. Score remaining resources: `+2` per exact tag match against Call Card `pains[]`, `+1` per match against `goals[]`, `+1` if current bucket/stage is in `stage_fit`.
4. Pass top 2 scored resources to `rep_agent` prompt. When the email is approved and sent, insert `(lead_id, resource_id, utcnow())` into `sent_resources`.

### 6.4 Revenue & Append-Only Commission Ledger (`src/set_sails/workflows/revenue.py`)
1. Triggered via Slack slash command (`/deal deposit`, `/deal won`, `/deal clawback`) or MCP tool `record_deal_event`.
2. Compute preview payout using `workspace/playbooks/commissions.yaml` (or negate original payout for `clawback`).
3. Enqueue `log_deposit`, `log_closed_won`, or `log_clawback` in `approval_items` with `approver_role="manager"` and post the card to `SLACK_PM_CHANNEL_ID` (idempotency key: `rev:{event_type}:{lead_id}:{opportunity_id}:{amount_cents}`).
4. **On manager approval (reject if actor is not in `roster.yaml -> managers`):**
   - Update Close Opportunity (status + `value_cents`) and log Custom Activity (for `deposit`/`closed_won`).
   - If `event_type == "deposit"` and `workflows.yaml -> deposit.create_next_day_onboarding_task` is true: call `close_client.create_task` due next business day ("Call prospect about onboarding") and schedule a Slack reminder for the closer.
   - Insert **one** immutable row into `commission_payouts` with `rule_snapshot_json` (for `clawback`, set `parent_payout_id` and negative `payout_cents`).
   - Emit event to `TrackerExporter` hook (pluggable adapter for management's existing closer/commission tracker once target tool is confirmed).
   - Cancel any pending follow-up cadence jobs for `lead_id`.

### 6.5 Approval Queue Executor (`src/set_sails/approvals/queue.py`)
Atomic claim pattern prevents double-clicks and enforces role separation:
```python
async def approve_item(db, item_id: str, actor: str, edited_payload: dict | None = None) -> ApprovalItem:
    item = await db.get(ApprovalItem, item_id)
    if not item:
        raise NotFoundError(item_id)
    if item.approver_role == "manager" and actor not in roster.manager_ids:
        raise ForbiddenApproverError(actor)
    # Atomic state transition: only 1 caller can transition pending/snoozed -> executing
    result = await db.execute(
        update(ApprovalItem)
        .where(ApprovalItem.id == item_id, ApprovalItem.status.in_(["pending", "snoozed"]))
        .values(status="executing", decided_by=actor, decided_at=utcnow())
    )
    if result.rowcount == 0:
        raise AlreadyDecidedError(item_id)
    await db.commit()
    # Execute side effect (Close API / payout) inside try/except:
    # - If edited_payload changed body text, insert DraftDiff row.
    # - If send_email used a resource_id, insert SentResource row.
    # - On success -> status="approved", store execution_result_json.
    # - On error   -> status="failed", store error_message (never silently swallow).
```

---

## 7. LLM Contracts & Prompts (`src/set_sails/integrations/llm_client.py`)

### 7.1 Call Card Schema (`schemas/call_card.py`)
```python
class CallCardSchema(BaseModel):
    call_type: Literal["strategy_call", "follow_up", "closing", "other"]
    outcome: Literal["completed", "deposit", "closed_won", "lost", "follow_up_needed"]
    goals: list[str] = Field(max_length=5)
    pains: list[str] = Field(max_length=5)
    objections: list[str] = Field(max_length=5)
    package_discussed: str
    pricing_finances: str
    budget_timeline: str
    commitments: list[str] = Field(max_length=5)
    next_call_booked: bool
    verbatim_quotes: list[str] = Field(max_length=3)
    summary_2_sentences: str
```
- **Compaction Prompt (`LLM_MODEL_CLOSER`):** System prompt instructs JSON-only output matching `CallCardSchema`, strictly grounded in the transcript, extracting concrete pain/goal keywords compatible with `matrix.yaml`, plus `package_discussed` and `pricing_finances` (deposit, payment plan, total price), max 450 tokens total.
- **Follow-Up Drafting Prompt (`LLM_MODEL_CLOSER`):** Inputs: `voice.md`, `workspace/skills/message_writing.md`, `workspace/skills/resource_picking.md`, live Close Lead + last 5 emails/notes, up to 3 latest `CallCard`s from SQLite, `next_call_booked`, `bucket`, and top 2 candidate resources from `resource_matcher`. Constraints: match rep voice, reference package/pricing on post-call recaps, **never use em-dashes (`—`) or banned AI phrases**, keep concise, include at most 1 resource naturally, end with a clear low-friction CTA.
- **PM / CEO Brief & Feedback Rollup Prompt (`LLM_MODEL_PM`):** Inputs: auto-derived `eod_reports` (plus any optional rep notes), Close `/report/activity/` metrics, pending approvals older than 4h, deals going cold, and weekly `feedback_events` tags. Output: concise executive summary (Wins & Cash, Show Rate & Pipeline, Bottlenecks, Rep Highlights, Weekly Quality Flags).

---

## 8. MCP Server Specification (`src/set_sails/mcp_server/server.py`)

Expose stdio + Streamable HTTP MCP transport so Antigravity, Claude, and OpenAI clients share the exact same backend and approval queue:

| Tool Name | Input Schema | Behavior |
|---|---|---|
| `list_approvals` | `{rep_slug?: str, status?: str = "pending"}` | Lists pending approval queue items with previews. |
| `decide_approval` | `{item_id: str, decision: "approve"\|"reject"\|"snooze", edited_body?: str, edited_subject?: str, actor: str}` | Runs the exact same atomic executor as Slack. |
| `get_lead_context` | `{lead_id: str}` | Fetches live Close lead + recent activities + DB Call Cards. |
| `draft_followup` | `{lead_id: str, rep_slug: str, channel: "email"\|"sms", goal_hint?: str}` | Runs `rep_agent` + `resource_matcher` and creates a pending `approval_items` row (never sends directly). |
| `record_deal_event` | `{lead_id: str, opportunity_id?: str, rep_slug: str, event_type: "deposit"\|"closed_won"\|"clawback", amount_cents: int, parent_payout_id?: str, setter_slug?: str}` | Computes commission preview and enqueues manager-only approval item. |
| `get_eod_status` | `{report_date?: str}` | Returns auto-generated rep EOD reports and latest CEO brief. |
| `get_pipeline_brief` | `{date_start?: str, date_end?: str}` | Returns structured Close Reporting metrics + stale approval/bucket summary (use official Close MCP for ad-hoc CRM search). |

---

## 9. FastAPI Routes (`src/set_sails/main.py`)

- `GET /health` -> `{"status": "ok"}`
- `POST /webhooks/close` -> verifies HMAC (`close-sig-timestamp`, `close-sig-hash`), deduplicates in `webhook_events`, dispatches `activity.meeting.*`, `activity.email.created`, `opportunity.updated`.
- `POST /webhooks/fathom` -> verifies Standard Webhooks (`whsec_`), deduplicates, runs `handle_fathom_recording`.
- `POST /slack/events` -> delegates to Slack Bolt `AsyncSlackRequestHandler` (when not in Socket Mode).
- `GET /approvals` & `POST /approvals/{id}/decide` -> REST mirror of approval queue for debugging/testing.

---

## 10. Phased Build & Objective Acceptance Tests

Implement one phase at a time. Run `pytest` after each phase; do not move on until all tests for that phase pass.

- **Phase 1 (`test_phase1_foundation.py`):**
  - SQLite tables (WAL mode) initialize cleanly on fresh file.
  - `workspace/` YAML loaders validate `roster.yaml` (reps + managers), `workflows.yaml`, `commissions.yaml`, `matrix.yaml`.
  - Close HMAC verifier and Fathom `whsec_` verifier pass valid signatures and reject tampered/expired payloads.
  - `FakeCloseClient` and `FakeFathomClient` round-trip leads, meetings, emails, and reports in `pytest`.
- **Phase 2 (`test_phase2_post_call_and_approvals.py`):**
  - Fathom webhook creates 1 `CallCard` with `fathom_url` (idempotent on replay) and enqueues 1 `send_email` approval item without writing raw files to disk.
  - Meeting ending with no Fathom triggers Slack status prompt at `+25m`; late Fathom arrival cancels/updates that prompt.
  - Concurrent double-approve on the same `approval_item` executes Close `send_email` **exactly once**; second call raises `AlreadyDecidedError`.
  - Editing an approval item before approving records a `draft_diffs` row and sends the edited text.
- **Phase 3 (`test_phase3_workflows_and_commissions.py`):**
  - Clicking `No-Show` #1 updates Close custom fields to `10_day_future_close`, schedules 3 touches + escalation job, and preserves Opportunity stage.
  - Clicking `No-Show` #2 (or firing escalation) transitions to `1_month_close` and cancels old touches.
  - Inbound `activity.email.created` (`direction == "incoming"`) cancels pending follow-up touches; outbound email (`direction == "outgoing"`) does **not**.
  - Resource Matcher never repeats a `resource_id` already recorded in SQLite `sent_resources`.
  - Rep attempting to approve `log_deposit` or `log_closed_won` raises `ForbiddenApproverError`; manager approval writes 1 immutable `commission_payouts` row; `log_clawback` appends a negative row referencing `parent_payout_id`.
- **Phase 4 (`test_phase4_reporting_and_mcp.py`):**
  - Scheduled EOD job derives rep numbers from Close, allows optional rep note, and scheduled CEO Brief job posts combined Close Reporting + SQLite summary.
  - All 7 MCP tools execute end-to-end against an in-memory SQLite DB with injected fake clients.
