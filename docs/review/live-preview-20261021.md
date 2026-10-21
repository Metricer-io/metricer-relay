# Live draft preview acceptance — 21 October 2026

Runtime code: `ad1b90d` (following `d39a300`), feature branch `feat/gusten-funnel-build`.
No merge to main. Scope: stable-link draft hosting and screenshot-independent delivery.

## Verification

- Affected preview/Gusten/dispatcher tests plus the unchanged MCP path/command safety check:
  **82 passed**, one existing FastMCP image-field deprecation warning. First restricted-environment
  attempt could not launch macOS sandbox workers; the same affected set passed with sandbox-exec
  available. No full suite or provider test was run.
- Browser testing found sandboxed forms suppressed even local submit events. Added allow-forms to
  the opaque sandbox while retaining `form-action 'none'`; external submission remains blocked.
  Re-ran only preview tests after this correction: **7 passed**.
- Valid HTTPS preview endpoint; local button reveals form, synthetic input produces a local
  confirmation explicitly stating no GHL appointment was created. No CRM/customer messages.
- A second sealed synthetic revision was published with the existing preview ID. The original URL
  remained identical; reload showed “Preview revision 2 · same link”.
- Browser checked at 390×844 and 1440×900. No model generation was used; this is a synthetic
  acceptance page, not the final Russell/JP funnel or proof of native GHL editing.
- Unit coverage includes ownership, stable updates, revocation, expiry, missing/traversing files,
  source/export hash tampering, symlink denial, CSP isolation and screenshot-unavailable jobs.

## VPS state established before changes

- Host `31.97.70.212`; SSH from the Mac with the existing key, never copied to Grok Bot.
- Active main source link remained at the older `metricer-relay-20261020-bcb98a0ffc4b` release;
  installed Python package was a wheel under the existing venv, not an editable source checkout.
- The root helper **had** been updated to the version in the `54579de` archive:
  SHA-256 `15693f547ca38c8f682774bdc8701f852a7d4f5386668489deb4011f80f5bbb7`.
- Active Claude pin: `sha256:5517eb319054d2b9b82861580788a2e6be310496bd2afd99ee0a2693b00f8d4c`.
- Active fake-Claude pin: `sha256:90723eb2d207188a1a9f74d5b6d4db2400b46a3099456243634e3bc5f9178ee8`.
- Egress was `enforce`; both existing Relay services were active; no active endpoint jobs.

## Changes made

- Added immutable preview source releases under `/opt/metricer-relay-previews/releases/` and its
  `app` link. Runtime source is `ad1b90d`.
- Added `relay-preview` system user and separate systemd service listening on loopback port 8767.
  It has read-only exports, cannot access Relay data/credentials/config and uses no Docker or model.
- Export root `/srv/metricer-relay-previews/data`, writable by relay-it, read-only to preview service.
- Added only `/etc/traefik/dynamic/metricer-previews.yml`, with dedicated HTTPS origin
  `preview.31-97-70-212.sslip.io`. The proposed Metricer preview subdomains had no DNS records;
  this isolated DNS hostname avoids changing the user's DNS account. A branded hostname can be
  configured later after DNS is created. Existing TLS validation was not bypassed.
- Added explicit `[preview]` endpoint configuration with screenshots disabled.
- Added `/etc/systemd/system/metricer-relay-it.service.d/preview-release.conf` setting PYTHONPATH
  to the reviewed preview release so the related tools/contract update load without changing the
  shared installed wheel or deploying anything to the private dispatcher.
- Restarted only the preview service and related public Relay endpoint. The private dispatcher,
  Invoice, Social Planner, image pins, root helper, worker.conf and egress were left untouched.
- Private rollback backup: `/root/metricer-preview-backup-d39a300`; synthetic v1/v2 inputs and
  link metadata retained privately under `/root/metricer-preview-*`. Secret preview URLs are
  intentionally not committed to this repository.

## Operational limits

Anyone holding a preview URL can view until its seven-day expiry/revocation. It is unlisted secret-link
access, not account-login access. Static local JS works; external integrations/submissions do not.
Real Gusten model runs remain blocked by the existing admission gate; this deployment does not activate
them. Native GHL acceptance is still unverified. The broken optional screenshot renderer is deferred.

## Rollback

Restore the endpoint config from the private backup, remove only the added preview-release endpoint
drop-in, daemon-reload and restart metricer-relay-it. Stop/disable metricer-relay-previews and remove
only its dedicated Traefik router. Keep exported revisions and backups intact. Main app link, installed
wheel, helper and worker configuration do not need restoration because they were not changed.
