# Grokbot OAuth for the integration endpoint (prepared 20 Oct 2026, NOT deployed)

Endpoint: `https://relay.metricer.io/mcp`. It uses the integration profile only: its own `relay-it` user, its own database, `worker = "fake"`, Claude off, and the helper's `it` profile (fake images, no credentials). The config refuses `[oauth]` together with any real worker.

## How access works

| Step | Who | What it grants |
|---|---|---|
| Discovery: `401` from `/mcp` points to `/.well-known/oauth-protected-resource/mcp`, which points to `/.well-known/oauth-authorization-server` | anyone | nothing |
| Dynamic client registration (`POST /register`) | anyone | **nothing**: a client id only. Callbacks must be Grok's (`https://grok.com/connectors-oauth-exchange-code/`, `https://grok.com/connectors/oauth/callback`) or Cursor's (`https://www.cursor.com/agents/mcp/oauth/callback`). There is a cap of 25 clients and 10 registrations per hour. |
| `GET /authorize` (PKCE S256 required; `resource` must be this endpoint) | the client | nothing: it redirects to the owner consent page |
| Consent page: owner passphrase **and** authenticator code, then Approve | **Jame only** | a single-use code (5 min) sent to the registered callback |
| `POST /token` with the PKCE verifier | the client | an access token (1 h) and a refresh token (30 days, rotating) |

**Controls on the consent page:**
- Each authenticator code works once.
- Five wrong sign-ins in 15 minutes lock sign-in, even for correct credentials. The lock is global: someone else's failures can lock you out for 15 minutes too, but they can't get in.
- A request is spent after three wrong attempts.
- Deny returns `access_denied`.
- Headers: CSP `frame-ancestors 'none'`; `form-action` limited to the callback's origin plus Cursor's known redirect chain (`cursor.com`, `http://localhost:8787`); `no-store`; `no-referrer`.

**Tokens:**
- Codes, access tokens and refresh tokens are stored only as SHA-256 hashes, in `/srv/metricer-relay-it/data/oauth.sqlite3`.
- A replayed code or a reused refresh token revokes everything issued from that grant.
- `POST /revoke` revokes the whole grant. One SDK quirk: public clients must send a `client_secret` field, which can be empty.
- `oauth revoke-client <id>` removes a client and kills its tokens.

**Ownership:**
- An OAuth client owns tasks as `oauth:<client_id>`; operator test tokens own them under their own names.
- Each sees only its own tasks.
- If Grok registers again (a new client id), tasks from the earlier client id are not visible to it.

**Owner credentials:**
- `/srv/metricer-relay-it/oauth/owner.json` (relay-it, 0600) holds a scrypt passphrase hash and the TOTP secret.
- `oauth owner-setup` writes it. It runs only in a terminal: it asks for the passphrase without echoing it and shows the TOTP secret only in that terminal.
- The service refuses to start if the file is missing or readable by group or others.

## Local test evidence (Mac, no deployment)

**`tests/test_oauth.py`:** 17 tests over real loopback HTTP covering:
- discovery;
- that registration alone grants nothing;
- the registration allowlist and rate limit;
- the consent page: wrong passphrase, wrong code, code replay, lockout, deny, CSP;
- PKCE and code theft by another client, code single use and expiry;
- access expiry, refresh rotation, family revocation on reuse, refresh expiry;
- revocation;
- ownership across two OAuth clients and an operator token;
- config guards: fake-only, https, owner file mode;
- the RFC 6238 test vector.

**Full suite:** 169 passed (`docs/review/after-oauth-tests.txt`).

**Mutation checks:** 15 of 15 caught (`docs/review/oauth-mutation-checks.txt`, `scripts/oauth_mutation_checks.py`).

**Live run of `metricer-relay serve --http`** with a throwaway owner:
- The OAuth flow went discovery → DCR → consent → token.
- `it_handoff_test.py` ran as the OAuth client and `succeeded` on `fake:success`. All 5 calls were refused for the operator token and for a second OAuth client.
- Refresh, reuse and revoke behaved as expected.
- No token appeared in the server log.

## Deployment (each step needs approval)

1. **Release.** Commit, push fast-forward to `main`, package the release. Includes the integration-profile helper, the sudo rule and the OAuth code.
2. **DNS (you, in Cloudflare).** Add `relay.metricer.io` as an A record to `31.97.70.212`, **DNS only** (grey cloud), so Traefik can get a Let's Encrypt certificate.
3. **`bash deploy/vps/install.sh`** from the new release (idempotent). It:
   - creates the `relay-it` user;
   - adds the `it` profile to `worker.conf`;
   - adds the sudo rule.

   This changes the helper and `worker.conf`, so **both checkpoint-2 records stop matching**. Real runs stay locked by that, and also by the two existing one-run markers.
4. **`bash deploy/vps/install-it.sh`.** It:
   - creates `/srv/metricer-relay-it` (config, `data/`, `oauth/`);
   - creates two operator test tokens in root-only files (`it-operator`, `it-ownership-probe`);
   - **stops before starting anything** and prints the owner-setup command.
5. **Owner setup (you, in your SSH session):**
   `runuser -u relay-it -- /opt/metricer-relay/venv/bin/python -m metricer_relay --config /srv/metricer-relay-it/relay.it.toml oauth owner-setup`
   Choose a passphrase (12+ characters), add the shown secret to your authenticator app, and confirm one code. Nothing is shown to me.
6. **`bash deploy/vps/install-it.sh` again.** It:
   - checks the owner file (relay-it 600);
   - starts `metricer-relay-it` on `127.0.0.1:8766` (loopback check);
   - writes `/etc/traefik/dynamic/metricer-relay.yml` atomically, with two routers: MCP and discovery at 5 req/s, and `/token`, `/register`, `/oauth/consent` at 1 req/s with a burst of 10;
   - diffs the production containers.
7. **Server-side checks (me):**
   - the discovery URLs over public HTTPS;
   - `it_handoff_test.py` with the two operator tokens;
   - the production diff;
   - both fake validations again: `validate-fake.sh` (Codex) and `validate-fake.sh claude`.

   No real worker runs.
8. **Tim connects Grokbot:**
   - Add a remote MCP server with URL `https://relay.metricer.io/mcp` and OAuth authentication. No token or secret is pasted anywhere; the client registers itself.
   - Grok opens the Relay consent page. Check the client and callback, enter your passphrase and authenticator code, and Approve.
   - Tim then runs one synthetic handoff: `submit_task` (synthetic context ids) → `inspect_context` → `start_job` → `get_status` → `get_result`.
9. **Rollback.** Remove `/etc/traefik/dynamic/metricer-relay.yml`, then `systemctl disable --now metricer-relay-it`. To cut Grokbot off without removing the endpoint, run `oauth revoke-client <id>`.

## Not covered / open

- **CIMD clients** (a URL as `client_id`, e.g. `https://grok.com/oauth/mcp-client.json`) are not accepted; only DCR. If Grok's connector page uses CIMD instead of DCR, registration will fail visibly and this needs a follow-up.
- The real Grok callback path is proven only for the GHL MCP (same allowlist). It is untested against this server until step 8.
