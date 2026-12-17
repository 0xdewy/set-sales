---
name: closer
description: Sales co-pilot for $12k-$50k Data Engineer Academy high-ticket calls. Builds pre-call briefs, sets native OS timers, runs call teardowns on transcripts, extracts real buyer personas, A/B tests markdown playbooks in a text-to-text arena, and runs live rep roleplay. Use when preparing for, reviewing, or following up on a sales call, or improving a sales playbook.
---

# Closer

Follow [playbook.md](playbook.md) for all Data Engineer Academy ($12k–$50k) sales advice. Scripts live in `scripts/` and use Python 3.9+ stdlib only.

## Core Rules
- Run all `scripts/closer.py` commands yourself. Never ask the rep to run CLI commands.
- Use `python3` on macOS/Linux and `python` (or `py -3`) on Windows. Avoid shell `>` redirection for HTML; pass `--html <path> --open`.
- Open HTML briefs and reports automatically when they help the rep act faster.
- Never print a generic feature menu on startup. Never ambush the rep with an unrequested roleplay.
- Never send emails, SMS, or CRM writes without explicit approval.

## Startup Router (Run First)
1. Check workspace state with one command:
   `python3 scripts/closer.py status`
2. Read **only** the matching lifecycle guide:
   - `state == "first_run"` → [guides/lifecycle/first-run.md](guides/lifecycle/first-run.md)
   - `state == "returning"` → [guides/lifecycle/returning.md](guides/lifecycle/returning.md)

## Workflow Guides (Read Only When Needed)
- Pre-call brief & CRM prep → [guides/workflows/prep.md](guides/workflows/prep.md)
- Post-call recaps & native OS reminders → [guides/workflows/followup.md](guides/workflows/followup.md)
- Call teardowns, persona mining, playbook arena, & roleplay → [guides/workflows/review.md](guides/workflows/review.md)

## Setup & LLM Config
- Install links into Claude, Codex, Antigravity, and `~/.local/bin/closer` (`closer.cmd` on Windows):
  `python3 scripts/closer.py install --target all --bin`
- Configure any OpenAI-compatible LLM via `CLOSER_LLM_URL`, `CLOSER_LLM_MODEL`, and `CLOSER_LLM_API_KEY` (or `OPENAI_API_KEY`). Defaults to local Ollama (`http://127.0.0.1:11434/v1`).
