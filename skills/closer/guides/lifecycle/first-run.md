# First-Run Startup

The rep has not initialized Closer in this workspace yet. Deliver immediate value on the first turn.

## Do Not
- Never ask the rep to run a terminal command.
- Never ask the rep to paste an API key into chat.
- Do not list a generic menu of Closer features.
- Do not launch a fake roleplay unless the rep explicitly asks to practice.
- Do not invent CRM data if no CRM is connected.

## Steps
1. **Detect CRM access (check in order):**
   - **MCP:** Check if Close MCP or `set-sails` MCP tools are available in this session.
   - **Local Close API:** Check `crm_connected` from `closer.py status`.
2. **Initialize profile.** If you know the rep's name (from their prompt or workspace), save it now:
   `python3 scripts/closer.py init --rep "<Name>" --crm <close_mcp|set_sails_mcp|close_api|none>`
3. **Act immediately based on CRM access:**
   - **If CRM IS connected (MCP or `crm_connected: true`):**
     1. Pull today's upcoming calls (`python3 scripts/closer.py calls --rep "<Name>"` if using local Close API, or via MCP).
     2. Read [../workflows/prep.md](../workflows/prep.md), fetch the next call's lead context (`closer.py lead <lead_id>` or MCP), build the interactive Call Cockpit, and open it in the browser immediately.
     3. List the rest of today's calls in one line each, highlight the top 2 watch-outs for the next call, and ask for feedback on the brief.
   - **If NO CRM is connected yet:**
     1. Run the blocking local setup flow right now (use a 300s command timeout if your tool supports it):
        `python3 scripts/closer.py connect --rep "<Name>"`
        This opens the local `127.0.0.1` form in the rep's browser and waits until they click Connect—do **not** ask the rep to reply "done".
     2. As soon as `connect` returns `{"connected": true, ...}`, immediately pull today's calls (`closer.py calls`), build and open the interactive Call Cockpit for the next call, and present the briefing in the same turn.
     3. Only if `connect` times out with `{"connected": false}`, ask for their next call's lead name and time so you can build that brief instead.
