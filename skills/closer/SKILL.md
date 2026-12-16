---
name: closer
description: Sales co-pilot for $12k-$50k Data Engineer Academy high-ticket calls. Builds pre-call briefs, sets native OS timers, runs call teardowns on transcripts, extracts real buyer personas, A/B tests markdown playbooks in a text-to-text arena, and runs live rep roleplay. Use when preparing for, reviewing, or following up on a sales call, or improving a sales playbook.
---

# Closer

Follow [playbook.md](playbook.md) for all sales advice. Scripts live in `scripts/` and use Python 3.9+ stdlib only.

Configure any OpenAI-compatible LLM via `CLOSER_LLM_URL`, `CLOSER_LLM_MODEL`, and `CLOSER_LLM_API_KEY` (or `OPENAI_API_KEY`). Defaults to local Ollama (`http://127.0.0.1:11434/v1`).

## Install for local harnesses
- Link skill into Claude, Codex, and Antigravity plus `~/.local/bin/closer`:
  `python3 scripts/closer.py install --target all --bin`
- Remove links: `python3 scripts/closer.py install --uninstall --bin`

## Prepare for a call
1. Collect what the user knows: current role/comp, target role, past attempts, runway, partner, weekly hours.
2. Write `brief.json` (keys: `title`, then sections like `Goal`, `Discovery Questions`, `Likely Objections`, `Recommended Tier`).
3. Render and open: `python3 scripts/closer.py brief brief.json > brief.html && python3 scripts/closer.py view brief.html`.

## Follow up & native timers
1. Draft a concise peer-to-peer recap (under 150 words). Never send without user approval.
2. Set native OS timers (`systemd --user` on Linux, `launchd` on macOS, detached fallback):
   `python3 scripts/closer.py remind 25m "Check Fathom recording" --open brief.html`
3. Use `10d`, `30d`, `90d` for the no-show track.
4. Manage timers with `closer.py list`, `closer.py cancel <id>`, and `closer.py check`.

## Call teardown (transcripts -> exact fixes)
- Grade one call or a whole folder of `.json`/`.txt`/`.md` transcripts on the 7-dimension high-ticket rubric:
  `python3 scripts/closer.py teardown transcripts/ --html teardown.html --open`

## Mine real buyer personas (drop-in when real transcripts arrive)
- Extract real buyer profiles, hidden doubts, and objections from real calls:
  `python3 scripts/closer.py extract-personas transcripts/ --out personas.json`

## Text-to-text playbook arena (A/B test playbooks)
- Pit two markdown playbooks against realistic buyers in full natural-language calls, judged on rubric score, advance rate, clean disqualification, and regret risk:
  `python3 scripts/closer.py arena playbook.md playbook_v2.md --personas personas.json --html arena.html --open`

## Live rep roleplay
- Practice tough objections in the terminal and get an instant call teardown:
  `python3 scripts/closer.py roleplay qa_toronto_skeptic --personas samples/personas.json`
