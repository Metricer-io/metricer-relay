# Milestone: Grokbot's first synthetic round trip over OAuth (20 Oct 2026)

Tim (Grokbot) connected to `https://relay.metricer.io/mcp` with OAuth, and Jame approved the connection on the consent page. Tim then ran one synthetic task through the fake worker and retrieved the result. Real workers, real Russell context and GHL were not involved.

| | |
|---|---|
| Deployment | release `metricer-relay-20261020-0dd48aa85562` (commit `0dd48aa`), integration profile only |
| Endpoint | `https://relay.metricer.io/mcp`, Let's Encrypt certificate, DNS only to the VPS |
| OAuth client | `6a8f1354-9b70-44c3-9b89-74a9ed93150e`, registered 23:09:54 UTC as "Cursor" with callback `https://www.cursor.com/agents/mcp/oauth/callback` (Grok Bot's connector path) |
| Owner approval | consent page at 23:10–23:11 UTC: one wrong sign-in attempt, then Approve; the token exchange came from Grok's backend |
| Task / job | `task_3225fdb8da4a4d49b17b` / `job_15feed3dd7294d299f45`, owner `oauth:6a8f1354-…`, created 23:11:47 UTC |
| Worker | `fake:success` via the helper's integration profile (`relay-worker-run run … fake`), no credentials mounted |
| Context | the 3 synthetic entries (1,157 characters, all labelled `synthetic`) |
| Result | `succeeded`, exit code 0, returned to Tim as a draft for Russell/Jame review |

**Server records, read-only after the run:**
- Grokbot registered 3 clients and had 4 registrations refused (`400`). Only one client received tokens. The other two hold no tokens and can be removed with `oauth revoke-client`.
- The refusals were not logged with reasons, so which metadata Grok first tried is unknown.
- Tim's tokens (1 access, 1 refresh) are live. One failed sign-in is counted in the lockout window.

**Earlier server-side checks on the same deployment:**
- Public discovery and the unauthenticated `401`.
- Registration alone grants nothing; deny returns `access_denied`.
- Operator handoff `task_3556b407884a4d8190b4`, with 5 of 5 ownership refusals.
- Both fake validations refreshed: Codex 23:07 UTC, Claude 23:08 UTC.

**Unchanged:**
- Both one-run markers are still in place (`checkpoint3-real-run.started` and `checkpoint3-claude-real-run.started`), so there are no real runs.
- Production containers have the same IDs, and none were restarted.
- `scout.yml` is untouched.
