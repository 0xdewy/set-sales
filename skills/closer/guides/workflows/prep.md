# Pre-Call Prep & Interactive Call Cockpit

Build and open an interactive Call Cockpit before every live call. Never output flat generic checklists or raw unclickable URLs.

## 1. Gather Deep Intel
1. **CRM context:**
   - **MCP connected:** Pull the full lead record, emails, SMS, notes, and prior call cards from Close MCP or `set-sails` MCP.
   - **Local Close API (`crm_connected: true`):** Run `python3 scripts/closer.py calls` and `python3 scripts/closer.py lead <lead_id>`. Notice auto-detected `warnings`, `meeting_links`, `conflicting_meeting_links`, `close_url`, `linkedin_urls`, and `primary_contact`.
   - **No CRM:** Use what the rep provides and flag gaps to uncover live.
2. **External context:** If a LinkedIn URL or company name is present and web search is available, check role seniority, recent layoffs, or team scope.
3. **Win Brain:** Run `python3 scripts/closer.py brain` (optionally `--archetype <type>`) to pull proven openers, rebuttals, and blockers from past calls.

## 2. Diagnose Before Writing (Think Like a $50k Closer)
- **Fit Verdict:** Score upfront as `STRONG FIT`, `VERIFY FIT`, or `HIGH DISQUALIFY RISK`. Apply visa/region rules in [../../playbook.md](../../playbook.md). Flag non-Data/AI tracks, unrealistic timelines (e.g., 30 days), or brand-new searches ("started last week").
- **Hidden Tension:** Contrast what the buyer *says* vs what they *do* (e.g., says culture > pay, but earns $250k and wants out in 30 days).
- **3-Branch Call Map:** Define exact conditions for `Pitch`, `Downsell`, and `Clean Disqualify`.
- **Offer Thesis & ROI Math:** Pick ONE primary tier, one downsell, and enter real `current_comp`, `target_comp`, and `price` for the live payback calculator.
- **Sharp Questions Only:** 4–6 deal-deciding questions (scope fit, timeline reality, skill gap, comp floor, partner sign-off). No fluffy recruiter questions.

## 3. Write Cockpit JSON (`~/.closer/briefs/<lead-slug>.json`)
Use this structured schema:
```json
{
  "title": "Vic — 4:15 PM CT",
  "subtitle": "Director of Tech · 19:15 your time",
  "starts_at": "2026-12-16T22:15:00Z",
  "verdict": "HIGH DISQUALIFY RISK",
  "verdict_note": "30-day timeline + digital transformation scope",
  "meeting_links": [{"label": "Invite Zoom", "url": "https://zoom.us/j/..."}],
  "close_url": "https://app.close.com/lead/lead_xxx/",
  "linkedin_url": "https://linkedin.com/in/...",
  "phone": "+1-555-0100",
  "alerts": ["Two Zoom links exist — clarify before joining.", "Morning text sent early — clear up time if asked."],
  "meta": {"Comp": "$200k–$300k", "Region/Visa": "US Citizen · Chicago", "Target Tier": "Diamond ($50k) or DQ", "Buyer Style": "Peer / Direct"},
  "focus_rule": "Test 30-day hard stop and Data/AI vs IT scope in minute 2.",
  "opener": "Vic, saw your 23 years leading data and infra — let's check quickly if our executive track fits a 30-day timeline, and if not I'll tell you straight.",
  "xray": {
    "stated_vs_real": "Says culture > pay, yet earns $200k–$300k and wants a move in 30 days — real pain is loss of control/budget.",
    "buyer_style": "Senior Director — skip warm small talk, earn peer respect in 60 seconds.",
    "facts": ["23 yrs in data, apps, infra", "Started searching 1 week ago (high DIY risk)"]
  },
  "questions": [
    {"q": "Are you targeting Data/AI leadership or broad IT transformation?", "why": "Core DEA fit gate"},
    {"q": "If the right role takes 90 days instead of 30, what breaks?", "why": "Tests if 30 days is real or frustration"}
  ],
  "branches": [
    {"kind": "pitch", "label": "PITCH DIAMOND ($50k)", "if": "Wants VP/Director of Data/AI and flexible to 90–180 days", "then": "Anchor on Director mocks + CEO Chris calls + 20-interview MBG."},
    {"kind": "downsell", "label": "SILVER ($15k)", "if": "9-10/10 AI/data baseline and only needs executive interview flow", "then": "Verify baseline first; offer Silver Job Apply (no MBG)."},
    {"kind": "disqualify", "label": "CLEAN DISQUALIFY", "if": "Hard 30-day deadline or non-Data IT transformation", "then": "Say no cleanly; offer a 30-day check-in if his search stalls."}
  ],
  "offer": {"recommended": "Diamond ($50k)", "downsell": "Silver ($15k)", "disqualify": "Hard 30-day deadline or non-Data/AI track"},
  "roi": {"current_comp": 250000, "target_comp": 325000, "price": 50000},
  "objections": [
    {"label": "Started 1 wk ago (DIY)", "rebuttal": "Totally fair to test the market first. What happens if your first 20 exec applications go quiet?", "proof": "https://..."},
    {"label": "30-day timeline", "rebuttal": "Executive loops rarely close in 30 days. Let's separate escaping fast from landing the right $325k+ seat."}
  ],
  "resources": [{"title": "Executive ROI Case Study", "url": "https://...", "why": "Matches $250k+ Director tier"}],
  "brain_tips": ["From past calls: ask about partner sign-off before quoting $50k."]
}
```

## 4. Render, Open & Schedule T-10m Auto-Pop
Run these commands yourself:
1. `python3 scripts/closer.py brief ~/.closer/briefs/<slug>.json > ~/.closer/briefs/<slug>.html`
2. `python3 scripts/closer.py view ~/.closer/briefs/<slug>.html`
3. If `starts_at` is >10 minutes away, schedule the T-10m cockpit pop-up:
   `python3 scripts/closer.py remind-call "<starts_at_iso>" "<Lead Name>" --open ~/.closer/briefs/<slug>.html`
