# Integration worker network: measured restrictions and the provider-only question (20 Oct 2026)

The measurements below describe the original deployment. The integration-only fix now uses `--network none`; see the implementation note below. Real-worker networking is unchanged.

## Method

1. **The helper's own check, run the way the service calls it.** `runuser -u relay-it -- sudo -n relay-worker-run check` runs the integration profile. All checks were ok:
   - fake images pinned;
   - network `bridge icc=false ipv6=false`;
   - firewall present;
   - uid 994, no capabilities, `no_new_privileges`, read-only root;
   - only `/work`, `/work/out` and `/no-credentials` mounted;
   - `egress_blocked` ok, and `egress_https` reached `api.anthropic.com:443`.
2. **A wider probe in a throwaway container** (`--rm`, removed afterwards) with the integration worker's network-relevant flags:
   - the fake image, `--network relay-worker`, `--user 994:980`;
   - `--cap-drop ALL`, `no-new-privileges`, `--read-only`;
   - no task folder and no credentials.

## What the integration (fake-only) worker can reach

| Destination | Result |
|---|---|
| DNS through Docker's resolver (`127.0.0.11`): chatgpt.com, api.anthropic.com, example.com, mcp/relay.metricer.io | resolves |
| TCP 53 to the three upstream resolvers (1.1.1.1 tested) | **open** |
| TCP 53 to any other resolver (9.9.9.9) | blocked |
| **TCP 443 to any public address**: chatgpt.com, api.anthropic.com, example.com, github.com, 1.1.1.1 and 8.8.8.8 (DNS-over-HTTPS) | **open** |
| TCP 80, 22, 25 to public addresses | blocked |
| UDP other than DNS to the resolvers (QUIC included) | dropped (by rule; not probed) |
| The VPS itself: public IP (so `mcp.metricer.io` and `relay.metricer.io`), bridge gateway 172.30.0.1, the default Docker bridge | blocked |
| GHL MCP internal 172.16.1.1:3410, other private ranges, cloud metadata 169.254.169.254 | blocked |
| IPv6 | no address (loopback only); ip6tables drops br-relay |

**Conclusion:**
- The rules work as designed: the host, GHL, production containers, private networks and metadata are unreachable.
- But the design is "any public HTTPS". The fake integration worker uses no network at all, yet it could reach any HTTPS site on the internet, plus a DNS path through the upstream resolvers.
- The fake integration worker holds no secrets (synthetic context, no credentials), so today's exposure is small. It is still more than it needs.

## Is provider-only access practical?

**For the integration profile: yes, and it's simple.** Run its containers with `--network none`, which removes HTTPS and DNS entirely. The fake workers make no network calls, so the round trip is unaffected.
- **Change:** one branch in the helper's `run_flags` and `check_it`, plus tests.
- **Cost:** the helper is part of the deployment fingerprint, so both checkpoint-2 records go stale and both fake validations must run again. That needs no real run, and the run markers are unaffected.

**For the real Codex and Claude workers: practical only with a hostname-filtering proxy, not with IP rules.**

1. **IP allowlists don't express "provider only" for Codex.**
   - `chatgpt.com` resolves to Cloudflare anycast (104.18.32.47, 172.64.155.209). The same Cloudflare ranges serve unrelated sites; `example.com` resolved to 104.20.x / 172.66.x.
   - Allowing chatgpt.com's addresses would therefore allow much of Cloudflare's customer base, and the addresses change.
   - Claude is better placed: `api.anthropic.com` resolved to 160.79.104.10, an Anthropic-operated block. An IP rule there is plausible, but first check it against Anthropic's published ranges.
2. **The workable design is an egress proxy with a hostname allowlist:**
   - Workers sit on an `internal` Docker network with no route out and no DNS.
   - Their only exit is a small CONNECT proxy that permits only listed hostnames on 443. Both CLIs honour `HTTPS_PROXY`; that still needs confirming per CLI version before relying on it.
   - The proxy also closes the DNS path, because workers no longer resolve names themselves.
   - Limits: it filters the CONNECT target, not what is sent inside TLS. Domain fronting on a shared CDN remains a theoretical bypass; Cloudflare largely rejects it.
3. **The exact hostname list is not known yet, and guessing it would break runs.**
   - Seen so far: `chatgpt.com` for Codex (the readiness target) and `api.anthropic.com` for Claude.
   - Not measured: token-refresh hosts for each subscription login (for example OpenAI's and Anthropic's auth endpoints), WebSocket endpoints, and any telemetry that escapes the disable flags.
   - Measuring them needs a real run with the proxy in log-only mode. Both run markers block that, so it needs a separate approval.

## Proposed order (each step needs approval; nothing applied)

1. **Integration profile → `--network none`.** Re-run both fake validations and the handoff test. No real run is needed.
2. **Prepare the proxy for real workers in log-only mode:** an internal network, an allowlisted CONNECT proxy, and `HTTPS_PROXY` in the worker flags. Validate it with the fake workers only.
3. **With your approval of one real run per family,** record the hostnames each worker actually uses. Then switch the proxy to enforce that list and drop the direct 443 rule.


## Integration-only implementation (20 Oct 2026)

The helper selects `--network none` for both fake backends under the integration profile.
Readiness checks that public HTTPS and numeric HTTPS/DNS destinations are blocked and that
the container has only the loopback interface. Main-profile readiness still requires provider
HTTPS. No credentials or real-worker permissions are added to the integration profile.
Deployment requires refreshing both fake validations and the public synthetic handoff.

The provider proxy is follow-up work only, not part of this release. It is not implemented.
A live Grokbot-to-Claude run also remains separate: the OAuth endpoint, integration helper
and credential mounts continue to refuse real workers. Both real-run markers remain in place.
