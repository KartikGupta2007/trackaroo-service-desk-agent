# AI logs

The whole project was built with Claude Code (CLI), on 9 Dec 2026. These files are the exported sessions.

| File | What happened | Model |
|---|---|---|
| [session-1-agent-backend-and-eval.md](session-1-agent-backend-and-eval.md) | Plan mode first, from `BRIEF.md`, the schemas and the starter code. Then the agent: one Groq call per thread, booking and escalation decided in code, idempotent tickets, rate-limit pacing. Then dev eval runs and fixes, `results.json` and `DECISIONS.md`. | Claude Opus 5.5 |
| [session-2-advisor-desk-landing-and-polish.md](session-2-advisor-desk-landing-and-polish.md) | Continues session 1 after its context filled up (it opens with the summary). Covers the advisor desk at `/app`, the landing page at `/`, and reply drafts that check open slots read-only. Then a polish and verification pass, fixes from the audit, the desk without an access code (with "No AI credits left" messages), this export, and the Render deploy with UptimeRobot checks. | Claude Opus 5.5 |
| [session-2-subagent-read-only-backend-audit.md](session-2-subagent-read-only-backend-audit.md) | A read-only subagent that audited token use, slot-check latency and edge cases. Its findings were checked by hand before any fix. | Claude Fable 5.2 |

## How the AI was directed
- **Plan before code:** the first prompt ran in plan mode. Read the brief, schemas and starter code, then agree the plan.
- **Hard rules repeated in prompts:**
  - never book a slot the customer did not ask for;
  - never call `/admin/*`;
  - keep `POST /process` frozen once it was measured;
  - keep the evaluator endpoints ungated;
  - never print the API key;
  - no co-author lines in commits.
- **Measure, then change:** every agent change was checked with a dev eval run (`eval/runs/`), and the honest numbers went into `results.json`. Later audit fixes that would need another eval (prompt and token cuts) were left out on purpose.
- **Verify in the real app:**
  - the UI was checked in a real browser (`agent-browser`) at 1440 px and 390 px, with keyboard only and with reduced motion;
  - the backend was checked with `pytest` and a clean `docker compose` build.

## Tools used
- Claude Code tools: Bash, Read/Write/Edit, plan mode, a subagent, and web search/fetch for Groq's limits.
- Command-line tools: `agent-browser` for screenshots, `gh` for GitHub, and Docker.

## What the export leaves out
The logs were exported from Claude Code's session files and keep:
- user prompts, including messages sent while Claude was working;
- Claude's replies;
- every tool call, with its result.

Left out or changed:
- **Removed:** screenshots, Claude's private thinking, harness-injected system reminders and internal records.
- **Trimmed:** long tool inputs and results, to 1,500 characters each.
- **Redacted:** API keys, `.env` values and personal contact details.

A check after the export found no Groq key prefix and no `.env` value anywhere in this folder.

The export was refreshed just before the commit that last changed this folder, so the last few replies of session 2 are not in it.
