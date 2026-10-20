# Browser-free content activation

Relay sends selected, approved Hub exports to dedicated subscription CLIs. It does **not** open
or synchronize ChatGPT Projects, import their conversations, or remove subscription limits.
Hub remains the source of business truth. GitHub stores implementation and reusable procedures,
not business/personal exports, original assets, credentials, task prompts or generated artifacts.

## Roles and tools

JP uses `jp_copy_v1` for social-copy options. GaryVee uses `gary_design_brief_v1` for a design brief
from explicitly selected copy. Jame Preneur uses `jame_story_v1` and must return an honest blocked
draft when no real incident is supplied. Other JP lanes remain in his canonical skills, unloaded
for this task. Calendar work and funnel building are separate capabilities.

Text flow: submit_task -> inspect_context -> start_job -> get_status -> get_full_draft.
The public OAuth process stays fake/off, has no provider credentials, and only queues requests.
A separate non-root dispatcher checks a root-owned caller/model/context/hash/expiry/allowance
policy and enforces one job at a time, 300 seconds, no retries. Each selected role/skill/data file
counts toward the 16,000-character budget. Personal facts cannot be registered for company roles.
An account metadata probe confirms included ChatGPT subscription usage before real text work.

Image flow: submit_image_request(design_job_id, slide_index, idempotency_key, relay_opt_in=true)
-> inspect its selected_text and manifest_hash -> start_image_request -> get_image_result.
Only a successful, owned, hash-validated GaryVee design job is accepted. The slide is frozen;
no arbitrary prompt, path, URL, executable or credential is exposed as an MCP argument.

The image lane uses Codex's built-in image tool through app-server, with the matching official
code-mode-host runtime in a **separate** image. It checks subscription identity, included usage,
and model availability. There is no Images API or paid-credit fallback. One image turn, one
image item, 300 seconds, no retries. Plan usage still applies; reported tokens are not an invoice.
Generated backgrounds contain no logos or copy. The compositor adds exact selected text and
verified original Sinar/Inter fonts and Met mascot. Unsupported Sinar glyphs use Inter.
Typography is checked before generation; text is never silently clipped, removed or rewritten.
The current layout follows the approved P3 starting direction; no new exact template is declared
approved. All outputs remain drafts. No GHL upload, scheduling, publishing or account writes.

## Network and ownership

Provider proxies permit exact CONNECT hostnames and matching TLS ClientHello SNI, preserving
end-to-end certificate checks. Private workers join internal networks with DNS forwarding disabled;
public integration fake containers have no network. Root-owned policies pin caller, models,
context/source-code/asset hashes, expiry, total and daily allowances. Spent markers prevent retry.
Original assets and private context are outside Git; the endpoint never mounts model logins.
Image results are fixed PNG artifacts, SHA-256 checked, returned as native MCP image content only
to their submitting OAuth client. Complete text drafts are paged and hash checked.

## Deployment and review

Install the release normally, then enable enforced proxies before activating content policies.
Refresh both existing fake validation records after deployment changes. Preserve every successful
baseline and all prior real-run lock files. Operator approval of the bounded content policy is a
separate authorization, not deletion of those locks.

Private configuration: [dispatch] mailbox/policy and optional [images] policy. Use the private
`metricer-relay-content` service as relay, never root. The endpoint's OAuth config stays fake/off.
When a policy expires or allowance runs out, prepare/review a new operator policy; never silently
extend it. No agent can change policies. Keep browser fallback until actual Grokbot acceptance.

Focused validation: exact manifest/source hashes, company/personal separation, ownership refusal,
changed-policy/source rejection, once-only queuing, failed-closed provider rules, complete output
retrieval, real selected-copy render and container cleanup. Tests do not establish creative approval.
