# Gusten funnel builds and live draft previews

Current priority: generate HTML/CSS/JS, review interactions through a stable HTTPS link, revise at
the same link. Screenshots are optional and **never gate a valid build**. This supersedes the older
screenshot-first deployment instructions. Preview hosting is not GHL publication.

## Workflow

1. Submit a Gusten task with `worker="claude"`, `output_contract="gusten_funnel_build_v1"` and the
   reviewed skills, Russell structure and JP copy. Existing real-worker admission rules still apply.
2. Inspect context, start the job, wait for completion, then call `get_result` / `get_full_draft`.
3. `publish_build_preview(job_id)` exports only that caller's succeeded, hash-pinned Gusten draft.
   It returns `preview_id`, `url`, `revision`, `draft_sha256` and `expires_at`.
4. Open the URL and check local interactions on desktop/mobile. The page runs within an opaque-origin
   sandbox. Popups, external requests, live form submissions and access to Relay credentials are blocked.
   Forms should use local JS to demonstrate their flow; no customer data should be entered.
5. Request a revised build as a new task with the prior implementation and requested changes in its
   selected context. Call `publish_build_preview(new_job_id, preview_id=existing_preview_id)`.
   The **same URL** now serves the new sealed revision. Reload the original link; responses are not cached.
6. `revoke_build_preview(preview_id)` immediately disables it. Only its owner can update or revoke.
   `get_result` returns the current `live_previews` for the owning caller's job.
7. Assemble the final approved page with native GHL elements in the GHL browser. Record GHL acceptance
   separately; the local preview never establishes native editability or approval to publish.

## Access and isolation

These are secret capability links, **not account-login-protected pages**. Anyone holding a link can
view it. Use synthetic/approved draft content, keep links private, and revoke when done. Links expire
seven days after publication/update. A revoked link is not reactivated: publishing to that preview ID
again rotates its secret token. Old sealed revisions are retained on disk for operator review; expiry
and revocation immediately stop serving them. No automated deletion is introduced.

The publisher copies only listed files from `out/build/`, verifies each exact size/hash, limits each
file to 5 MB and each preview to 25 MB, then atomically switches its revision pointer. The HTTP server
has read-only access to this export directory only; no task-folder mounts, Relay database, CLI login,
API keys, commands, directory listings, or upload endpoint. Each response rechecks its sealed hash.
Unlisted, expired, revoked, modified, traversing or symlinked files return 404. Only GET/HEAD is served.
URLs include a random 256-bit secret. Request access logging is disabled; keep proxy access logging off
for this hostname. Responses set no-store, no-referrer, noindex, nosniff and a restrictive CSP.

The trusted outer page embeds the generated page with `sandbox="allow-scripts allow-forms"`, without
allow-same-origin, popups or top navigation. allow-forms permits local submit events; form-action none still blocks network submissions. Its CSP restricts frames to this preview host. The
child CSP denies connections, forms, nested frames and external resources; local scripts/styles/assets
work. This is for static builds with local JS, not a backend application or a production booking form.

## Configuration

On the Relay **endpoint** which owns the jobs (not inside worker containers):

```toml
[preview]
root = "/srv/metricer-relay-previews/data"
base_url = "https://YOUR-DEDICATED-PREVIEW-HOST"
capture_screenshots = false
```

`root` and `base_url` must be supplied together. The HTTPS origin must differ from Relay OAuth's
origin. `capture_screenshots` defaults to false. Export-directory ownership must let the Relay endpoint
publish while the separate `relay-preview` service account can only read (setgid export root with group
relay-preview; published files are 0640). Workers have no access to this directory.

The HTTP process is separate:

```sh
PYTHONPATH=/opt/metricer-relay-previews/app/src /opt/metricer-relay/venv/bin/python \
  -m metricer_relay.previews --root /srv/metricer-relay-previews/data serve --port 8767
```

It binds **127.0.0.1 only**. Use `deploy/vps/metricer-relay-previews.service` and the separate Traefik
router template. A trusted operator can export an existing sealed job without starting another Relay
process or model run:

```sh
python -m metricer_relay.previews --root /srv/metricer-relay-previews/data publish-job \
  --config /srv/metricer-relay-it/relay.it.toml --job-id job_... --caller oauth:... \
  --base-url https://YOUR-DEDICATED-PREVIEW-HOST
# For a revision add --preview-id preview_...; never supply arbitrary filesystem paths through MCP.
```

## Build and QA contracts

The worker gets Read/Edit/Write only, restricted to `out/build/`; no Bash or MCP servers. Its
`build_files` contain paths and purposes only. Relay measures sizes and SHA-256 hashes itself, rejects
symlinks/unlisted paths and verifies artifacts again on delivery and retrieval. Stored drafts can have
zero screenshots or a verified desktop/mobile pair. Workers cannot supply screenshots or file hashes.
`get_build_file(job_id, file_index, offset)` retains owner, succeeded-job and hash checks.

Unobserved visual checks must say `not_run`; they cannot make local QA pass. `ghl_acceptance` stays
`unverified` in every worker answer. After browser validation, an operator may record a report pinned
to the succeeded job's draft hash using `ghl-acceptance record`; there is no worker/MCP acceptance tool.

If optional screenshots are explicitly enabled, Relay runs its fixed renderer after the worker exits,
without credentials/network. A renderer launch failure/timeout adds a note instead of failing a valid
build. Invalid/symlinked captured artifacts remain rejected. The existing renderer is known to fail
with `scriptEnabled=false`; fixing that is deferred and isn't a live-preview prerequisite.

## Real-worker status

This change does not remove the real-Gusten admission block, change model allowances, or bypass
root-owned dispatch policies. Enabling real generation is a separate bounded activation. Hosting and
revision testing can use sealed synthetic builds with no model call. Existing CLI/provider egress and
GHL publication boundaries remain unchanged.

## VPS release discipline

Read the installed helper hash, active release symlink, worker.conf image pins and current service
states before changing anything. Keep a private backup. Preview hosting needs no Docker/image rebuild.
Deploy only the reviewed source, separate preview unit/router and explicit endpoint preview config;
never change Invoice, Social Planner, auth files, provider policies or egress for this workflow.
Retain old source and pins for rollback. Tests must cover same-link revisions, cross-owner refusal,
expiry/revocation, traversal/symlink/tampering refusal and screenshot-independent fake-worker delivery.
Then do one real-browser synthetic interaction/update check; no full-suite or paid-model rerun needed.
