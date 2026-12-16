# Post-Call Loop, Follow-Up & Win Brain

Turn every finished call into a ready-to-approve recap, Close note, timer, and Win Brain entry with zero manual typing.

## 1. Run the Post-Call Package
When a transcript or pasted call summary is available, run:
`python3 scripts/closer.py postcall <transcript_or_notes> --lead "<Name>" --tier "<Tier>" --outcome <won|lost|disqualified|no_show|follow_up> --proof-url "<url>" --next-step "<step>" --html ~/.closer/briefs/<slug>-postcall.html --open --save-brain`

This extracts verbatim buyer quotes, flags one missed qualification question, and opens an HTML card with 1-click Copy buttons for:
- **Draft Recap Email** (<150 words, peer voice, buyer's own words)
- **Draft Follow-Up SMS** (2 lines)
- **Close CRM Note**

Never send an email, SMS, or CRM write without explicit rep approval.

## 2. Log to the Compounding Win Brain
If you did not use `--save-brain`, log the call outcome, blocker, and winning line so future briefs get smarter:
`python3 scripts/closer.py log --lead "<Name>" --outcome <won|lost|disqualified|no_show|follow_up> --tier "<Tier>" --archetype "<archetype>" --blocker "<blocker>" --winning-line "<line>"`

## 3. Schedule Native OS Timers
- **25-minute Fathom check:**
  `python3 scripts/closer.py remind 25m "Pull Fathom transcript & run post-call loop for <Name>"`
- **No-show track (`10d`, `30d`, `90d`):**
  `python3 scripts/closer.py remind 10d "No-show follow-up (10d): <Name>"`
- **Manage timers:** `closer.py list` | `closer.py check` | `closer.py cancel <id>`
