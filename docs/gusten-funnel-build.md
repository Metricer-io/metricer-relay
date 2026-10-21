# Gusten funnel build (fake Claude worker only)

Gusten is the implementation and QA role. It builds a local design preview of an approved funnel
structure (Russell) and copy (JP), takes desktop and mobile screenshots of the local file and reports
QA of that preview. It never publishes. The final page is built with native GHL elements by a separate
human or browser step, using the `ghl_assembly` map, and only a separate browser validation of that
GHL page can mark it accepted.

## Operator flow

1. `submit_task` with `role_id="gusten"`, `worker="claude"`, `output_contract="gusten_funnel_build_v1"`.
   Gusten with `worker="codex"` is refused. JP, GaryVee and Jame Preneur still require Codex.
2. `inspect_context`, then `start_job` with the `manifest_hash`.
3. `get_status`, then `get_result`. The summary holds `local_preview_qa`: every button and CTA with its
   label, colour, destination and planned GHL element. `ghl_acceptance` (top level) says whether a
   browser validation of the real GHL page was recorded; until then it is `unverified`.
   `build_file_index` lists each servable file with its `file_index`, path and sha256 (build files
   first, then screenshots).
4. `get_full_draft` for the complete JSON.
5. `get_build_file(job_id, file_index, offset=0)` for each listed file. No path is accepted: the index
   picks an entry of the validated draft's own list. Text comes back in 12,000-character pages.
   Screenshots come back as an image block plus a base64 text block. Check each `sha256` before using a file.
6. After the page is assembled in GHL, a separate browser step checks every button and CTA there and
   the operator records it (see "GHL acceptance" below).

## Contract `gusten_funnel_build_v1`

- `build_files`: path under `out/build/`, purpose, sha256, bytes. Preview only.
- `preview`: `local_preview_path` (`out/build/index.html`) and two screenshots, desktop 1440x900 and
  mobile 390x844, under `out/preview/`. Relay creates no public URL.
- `ghl_assembly`: each section mapped to a native GHL element (Headline, Paragraph, Button, Form, Image, Video, ...).
- `local_preview_qa` (worker-reported): forms, buttons and ctas (label, colour, destination,
  `planned_ghl_element`), desktop and mobile viewport checks, and `overall` (pass, fail or blocked).
- `ghl_acceptance`: must be exactly `"unverified"`. The worker cannot report native or editable
  buttons: those fields do not exist in its contract, and any other value is refused.
- `status="blocked"` needs `missing_inputs`, no files, no screenshots, no assembly,
  `local_preview_qa.overall="blocked"` and both viewports `not_run`.

Relay refuses (`output_invalid`) a build when:
- a button or CTA is not planned as a native GHL `Button` but `local_preview_qa.overall` is not `fail`;
- a form or viewport fails but `local_preview_qa.overall` is not `fail`;
- `ghl_acceptance` is anything but `unverified`, or the worker adds fields such as `editable_in_ghl`;
- any path leaves `out/build/` or `out/preview/`, or uses `..`, hidden parts or unusual characters;
- a listed file is missing, is a symlink, or differs from its listed size or sha256;
- a screenshot is not a PNG of its viewport size.

`get_build_file` applies the same owner check, succeeded-only rule and draft hash pin as
`get_full_draft`. It also re-checks each file's hash on every call.

After a Gusten run Relay also refuses (`output_invalid`) when the worker wrote anything in `out/`
outside `out/build/` and `out/preview/` (besides Relay's own files), left a symlink or special file
there, or used any tool call other than the ones below.

## GHL acceptance (separate browser validation, never the worker)

The browser step writes a JSON report for one job and one validated draft:

```json
{"job_id": "job_...", "draft_sha256": "<sha256 from get_full_draft>", "validator": "browser",
 "ghl_page_url": "https://...", "checked_at": 1793000000,
 "buttons": [{"label": "Book a demo", "native_button": true, "editable_in_ghl": true}],
 "notes": "..."}
```

The operator records it on the relay that serves the job (the endpoint, for dispatched jobs):

    python -m metricer_relay --config <relay.toml> ghl-acceptance record <job_id> <report.json>

Relay checks that the job is a succeeded Gusten build, that `draft_sha256` is the current validated
draft and that every button and CTA label of `local_preview_qa` is covered. It stores the report in
`<data_dir>/ghl-acceptance/<job_id>.json`, outside every task folder, so no worker can reach it.
`get_result` then shows `ghl_acceptance.status` = `verified` (every button native and editable) or
`rejected`. A missing, unreadable or stale report shows `unverified`. There is no MCP tool for this step.

## Dispatcher route (private side, bounded)

The content dispatcher (`content_dispatcher.py`, docs in `dispatch.py`) now accepts `role_id="gusten"`
with `worker="claude"` only. The root-owned policy then also needs `"claude_model"` (pinned) and a
`gusten` role whose context includes at least one `reference`. Admission is unchanged: Tim's OAuth
caller, the exact reviewed context ids and hashes, the contract, the policy version, a fresh request,
the run allowance, and readiness. For Gusten, readiness is the Claude family's: provider-only egress in
enforce mode, the Claude egress proxy ready, every `relay-worker-run check claude` result passing, and
the dedicated Claude login present. The dispatcher config may set `[claude] backend = "claude"` only
with a pinned `[claude] model`, which must equal the policy's `claude_model`.

Artifact delivery: after the private job succeeds, the dispatcher re-reads every listed build file and
screenshot from its job folder, re-checks each sha256 and copies it to
`outbox/<task_id>.files/<sha256>` (at most 5 MB per file, 25 MB per job), then posts the JSON result.
The endpoint re-validates the draft, reads each file only if it is the dispatcher account's own regular
file with the listed sha256, writes it at its listed path in the endpoint's task folder and runs the
same build verification as a local run. Any missing or different file makes the job `output_invalid`.
`get_build_file(file_index)` then serves the files from the endpoint like a local build.

Real Gusten runs stay blocked at inspection (`snapshot.py`) on both sides, whatever the policy says.

## Real-run wiring (in the code, not enabled)

- Claude CLI: `claude_argv` passes the `gusten_funnel_build_v1` JSON schema (`--json-schema`), the
  Gusten system prompt, `--tools Read,Edit,Write,Bash` and `--allowedTools` rules
  `Read(//work/out/build/**)`, `Edit(//work/out/build/**)` (Edit rules also cover Write) and
  `Bash(/usr/local/bin/relay-build-preview)`. With `--permission-mode dontAsk` everything else is
  meant to be denied. Other roles keep the tool-free argv. Relay's stream parser re-checks every tool
  call: file paths must sit under `out/build/`, and Bash must be exactly the preview command.
- Container: the root helper starts Claude containers with `--workdir /work`. `/work` stays
  read-only except `/work/out`, the network stays provider-only, credentials stay `/claude-home`.
- Browser: `deploy/vps/Dockerfile.worker` `fetch-browser` stage pins Chrome for Testing
  `chrome-headless-shell` linux64 **156.0.8078.47** (Stable, r1706539), SHA-256
  `0d5acc62c3e213f8c87d3c298d66ffcf9a236d12ea4b9f85318bf85dbc279daa` (zip, 125,799,226 bytes; recorded
  21 Oct 2026 from a download whose MD5 matched the bucket's `x-goog-hash`). A malformed pin or checksum
  mismatch fails the build. The `claude` image installs `deploy/vps/relay-build-preview`, which copies
  `out/build/` (regular files only), serves the copy on 127.0.0.1 with busybox httpd (never `file://`),
  turns scripts off, sends any other request to a dead proxy, and writes `out/preview/desktop.png`
  (1440x900) and `out/preview/mobile.png` (390x844), then prints each file's sha256 and bytes.
- Staging: `scripts/stage_content_context.py` accepts `role: "gusten"` (skill excerpts for task
  `funnel-build`, at least one `reference`) and reports `worker: "claude"`.

### CLI check (done on the Mac, 21 Oct 2026, Claude Code 2.1.304)

The exact argv from `claude_argv` (Gusten contract, a scratch job folder) was run against the installed
CLI. Note the image pins 2.1.303, so this must be repeated in the image (below).
- Logged out, API URL pointed at 127.0.0.1:9: every flag parsed; the init event offered exactly
  `Bash, Edit, Read, StructuredOutput, Write`, no MCP servers, permission mode `dontAsk`.
- One trivial live run (Sonnet, about $0.05): a Write under `out/build/` was allowed; a Write to
  `out/stray.txt` was denied (dontAsk); a Read outside the job folder was denied (`--restricted`);
  `/usr/local/bin/relay-build-preview` was permitted (it then failed: not installed on the Mac).
- **Open finding:** `echo hi` also ran, with no rule allowing it. The CLI auto-allows some read-only
  Bash commands in dontAsk mode, so `Bash(/usr/local/bin/relay-build-preview)` does not by itself
  confine Bash. Relay's parser still marks such a job `output_invalid`, but only after the command ran
  and its output reached the model. Whether `cat` or `ls` of paths outside `/work` (such as
  `/claude-home`) are auto-allowed was not established: the model declined to run those probes.
  Before enabling, either show in the image that such reads are denied, or remove Bash from the worker
  and have Relay run `relay-build-preview` itself after the worker exits.

## VPS steps (not run: no Docker or VPS access from the Mac)

From the repo root on the VPS, at the reviewed commit:

    # 1. Build the Claude images (the browser pin is now the Dockerfile default).
    docker build -f deploy/vps/Dockerfile.worker --target claude      -t metricer-relay-worker:claude-2.1.303 .
    docker build -f deploy/vps/Dockerfile.worker --target claude-fake -t metricer-relay-worker:claude-fake .
    # (the browser pin can also be passed explicitly; the build fails if it does not match:)
    #   --build-arg CHROME_HEADLESS_VERSION=156.0.8078.47 \
    #   --build-arg CHROME_HEADLESS_SHA256=0d5acc62c3e213f8c87d3c298d66ffcf9a236d12ea4b9f85318bf85dbc279daa

    # 2. Pin the new image ids in /etc/metricer-relay/worker.conf (IMAGE_CLAUDE_ID, IMAGE_CLAUDE_FAKE_ID).
    docker image inspect --format '{{.Id}}' metricer-relay-worker:claude-2.1.303
    docker image inspect --format '{{.Id}}' metricer-relay-worker:claude-fake

    # 3. Screenshot check inside the image, as the worker user, no network, synthetic page only.
    mkdir -p /tmp/gusten-shot/out/build && chmod -R 0777 /tmp/gusten-shot
    printf '<!doctype html><h1>Synthetic</h1><a href="#">Book</a>\n' > /tmp/gusten-shot/out/build/index.html
    docker run --rm --network none --read-only --tmpfs /tmp --user 65534:65534 \
      --mount type=bind,src=/tmp/gusten-shot,dst=/work --workdir /work \
      metricer-relay-worker:claude-2.1.303 /usr/local/bin/relay-build-preview
    file /tmp/gusten-shot/out/preview/desktop.png /tmp/gusten-shot/out/preview/mobile.png   # expect 1440 x 900 and 390 x 844

    # 4. Claude CLI version and argv check inside the image (no login, unreachable API URL).
    docker run --rm --network none --user 65534:65534 --tmpfs /tmp -e HOME=/tmp -e CLAUDE_CONFIG_DIR=/tmp/c \
      -e ANTHROPIC_BASE_URL=http://127.0.0.1:9 metricer-relay-worker:claude-2.1.303 /usr/local/bin/claude --version

    # 5. Helper readiness and the dedicated login (C1), then the Claude fake validation (C2).
    sudo /usr/local/sbin/relay-worker-run check claude      # expect claude_auth ok, egress enforce, proxy ready
    sudo /usr/local/sbin/relay-worker-run login claude      # only if claude_auth is not ok

## Still not enabled

Real Gusten runs stay blocked at inspection until Jame enables them in code, after:
- the Bash finding above is resolved (and the argv re-checked in the image's 2.1.303);
- the claude images are rebuilt with the browser pin, re-pinned in worker.conf, and the screenshot
  check (step 3) produces both PNGs at the right sizes;
- the helper change is deployed and the Claude fake validation (C2) re-run;
- the dedicated Claude login (C1) is in place on the VPS;
- a dispatch policy with `claude_model` and a reviewed `gusten` role is installed;
- GHL editability is checked by a browser validation against a real GHL page (`ghl-acceptance record`).

Today only `[claude] backend = "fake"` runs Gusten, and its build comes from `workers/fake_claude.py`.
