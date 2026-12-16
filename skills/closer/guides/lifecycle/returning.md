# Returning Workspace Startup

The rep has used Closer here before. Resume live work immediately without re-introducing the tool.

## Steps
1. **Surface overdue reminders.** If `reminders.overdue > 0` in `closer.py status`, run:
   `python3 scripts/closer.py check`
2. **Pull today's calls & stale deals (if MCP is connected OR `crm_connected: true`).**
   - Fetch upcoming calls (`closer.py calls` or MCP) and stale active deals untouched >48h (`closer.py stale` or MCP).
   - If the next call does not yet have a cockpit in `recent_briefs`, read [../workflows/prep.md](../workflows/prep.md), fetch deep lead context (`closer.py lead <lead_id>`), query `closer.py brain`, build and open the interactive Call Cockpit, and schedule the T-10m `remind-call` timer.
   - If there are 2+ calls today or stale deals needing a bump, also build and open the **Morning Battleplan** (`closer.py battleplan ~/.closer/briefs/battleplan.json --html ~/.closer/briefs/battleplan.html --open`) ranking calls by Expected Value (`Fit × Tier Price`).
3. **Give a tight briefing:**
   - Next upcoming call + Fit Verdict + 15-second focus rule + top 2 watch-outs.
   - Stale deals needing a 2-line bump and any pending reminders.
   - Ask for feedback on the cockpit or what to tackle next.
