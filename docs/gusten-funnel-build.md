# Gusten funnel build (fake Claude worker only)

Gusten is the implementation and QA role. It builds a local design preview of an approved funnel
structure (Russell) and copy (JP), takes desktop and mobile screenshots of the local file and reports
QA. It never publishes. The final page is built with native GHL elements by a separate human or
browser step, using the `ghl_assembly` map.

## Operator flow

1. `submit_task` with `role_id="gusten"`, `worker="claude"`, `output_contract="gusten_funnel_build_v1"`.
   Gusten with `worker="codex"` is refused. JP, GaryVee and Jame Preneur still require Codex.
2. `inspect_context`, then `start_job` with the `manifest_hash`.
3. `get_status`, then `get_result`. The summary holds the QA block: every button and CTA with its
   label, colour and destination, and whether it is a native, GHL-editable button. `build_file_index`
   lists each servable file with its `file_index`, path and sha256 (build files first, then screenshots).
4. `get_full_draft` for the complete JSON.
5. `get_build_file(job_id, file_index, offset=0)` for each listed file. No path is accepted: the index
   picks an entry of the validated draft's own list. Text comes back in 12,000-character pages.
   Screenshots come back as an image block plus a base64 text block. Check each `sha256` before using a file.

## Contract `gusten_funnel_build_v1`

- `build_files`: path under `out/build/`, purpose, sha256, bytes. Preview only.
- `preview`: `local_preview_path` (`out/build/index.html`) and two screenshots, desktop 1440x900 and
  mobile 390x844, under `out/preview/`. Relay creates no public URL.
- `ghl_assembly`: each section mapped to a native GHL element (Headline, Paragraph, Button, Form, Image, Video, ...).
- `qa`: forms, buttons, ctas, desktop and mobile viewport checks, and `overall` (pass, fail or blocked).
- `status="blocked"` needs `missing_inputs`, no files, no screenshots, no assembly, `qa.overall="blocked"`
  and both viewports `not_run`.

Relay refuses (`output_invalid`) a build when:
- a button or CTA is not a native, GHL-editable button but `qa.overall` is not `fail`;
- a form or viewport fails but `qa.overall` is not `fail`;
- any path leaves `out/build/` or `out/preview/`, or uses `..`, hidden parts or unusual characters;
- a listed file is missing, is a symlink, or differs from its listed size or sha256;
- a screenshot is not a PNG of its viewport size.

`get_build_file` applies the same owner check, succeeded-only rule and draft hash pin as
`get_full_draft`. It also re-checks each file's hash on every call.

After a Gusten run Relay also refuses (`output_invalid`) when the worker wrote anything in `out/`
outside `out/build/` and `out/preview/` (besides Relay's own files), left a symlink or special file
there, or used any tool call other than the ones below.

## Real-run wiring (in the code, not enabled)

- Claude CLI: `claude_argv` passes the `gusten_funnel_build_v1` JSON schema (`--json-schema`), the
  Gusten system prompt, `--tools Read,Edit,Write,Bash` and `--allowedTools` rules
  `Read(//work/out/build/**)`, `Edit(//work/out/build/**)` (Edit rules also cover Write) and
  `Bash(/usr/local/bin/relay-build-preview)`. With `--permission-mode dontAsk` everything else is
  denied. Other roles keep the tool-free argv. Relay's stream parser re-checks every tool call:
  file paths must sit under `out/build/`, and Bash must be exactly the preview command.
- Container: the root helper starts Claude containers with `--workdir /work`. `/work` stays
  read-only except `/work/out`, the network stays provider-only, credentials stay `/claude-home`.
- Browser: `deploy/vps/Dockerfile.worker` adds a `fetch-browser` stage (Chrome for Testing
  `chrome-headless-shell`, pinned by `CHROME_HEADLESS_VERSION` and `CHROME_HEADLESS_SHA256`; no
  default, so the build fails closed until the operator records a verified pin) and installs
  `deploy/vps/relay-build-preview` in the `claude` image. That command copies `out/build/` (regular
  files only), serves the copy on 127.0.0.1 with busybox httpd (never `file://`, so the page cannot
  load `/claude-home`), turns scripts off, sends any other request to a dead proxy, and writes
  `out/preview/desktop.png` (1440x900) and `out/preview/mobile.png` (390x844). It prints each file's
  sha256 and bytes.
- Staging: `scripts/stage_content_context.py` accepts `role: "gusten"` (skill excerpts for task
  `funnel-build`, at least one `reference` for the approved Russell structure or JP copy) and
  reports `worker: "claude"`. The package is still a private, unreviewed draft.

## Not enabled

Real Gusten runs are blocked at inspection, with or without provider-only egress, until Jame enables
them. The wiring above exists, but before a real run:
- the argv above must be checked against the installed CLI (2.1.303), as the tool-free argv was;
- the browser pin must be recorded and the claude images rebuilt and re-pinned in worker.conf;
- the helper change must be deployed and the Claude fake validation (C2) re-run;
- the dedicated Claude login (C1) must be in place on the VPS;
- the content dispatcher route must accept `gusten` with `claude`;
- GHL editability of the assembly map is still unverified against a real GHL page.

Today only `[claude] backend = "fake"` runs Gusten, and its build comes from `workers/fake_claude.py`.
