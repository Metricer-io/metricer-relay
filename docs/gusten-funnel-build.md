# Gusten funnel build (fake Claude worker only)

Gusten is the implementation and QA role. It builds a local design preview of an approved funnel
structure (Russell) and copy (JP) under `out/build/` and reports QA of that preview. The worker runs
no commands: after it exits, Relay itself renders the desktop and mobile screenshots (see
"Screenshots: Relay's own step"). It never publishes. The final page is built with native GHL elements by a separate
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

The worker is given (and its answer is validated against) the worker form of the contract, which has
no screenshot field and no file hashes. The stored draft (`get_full_draft`, `strategy.json`, the
dispatcher packet) is the worker's answer plus each build file's sha256 and bytes and the screenshots,
all measured or rendered by Relay itself after the worker has exited.

- `build_files`: the worker lists path under `out/build/` and purpose only; a `sha256`, `bytes` or any
  other extra field is refused. Relay reads each listed file (no symlinks anywhere on the path,
  regular files under `out/build/` only), and the stored draft adds its sha256 and bytes. Preview only.
- `preview`: `local_preview_path` (`out/build/index.html`) and `notes` from the worker; in the stored
  draft also `screenshots` (desktop 1440x900 and mobile 390x844, `out/preview/desktop.png` and
  `out/preview/mobile.png`), added by Relay. A worker answer that includes `screenshots` is refused.
  Relay creates no public URL.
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
- the worker supplies a hash or size for a file, or a listed file is missing, empty or a symlink (or
  later differs from the size and sha256 Relay recorded);
- the worker wrote anything in `out/` outside `out/build/` (besides Relay's own files), including
  `out/preview/` itself, or left a symlink or special file there;
- the worker used any tool call other than Read/Edit/Write inside `out/build/` (any Bash call, or a CLI
  that even offers Bash, is refused);
- Relay's preview step fails or times out, or a screenshot is missing, a symlink, not a complete PNG
  (signature, IHDR, IEND) or not exactly 1440x900 / 390x844, or `out/preview/` holds anything else.

`get_build_file` applies the same owner check, succeeded-only rule and draft hash pin as
`get_full_draft`. It also re-checks each file's hash on every call.

## Screenshots: Relay's own step

The worker has no Bash (see "CLI check" below for why). After the worker process has exited and its
answer has passed the worker contract, Relay (`service.py`, `_build_preview`) for a `draft` build:

1. checks `out/` holds only Relay's files and `out/build/` (no `out/preview/` yet, no symlinks);
2. runs a fixed argv from `workers.preview_command`, with no part taken from the worker:
   - Linux: `sudo -n /usr/local/sbin/relay-worker-run preview <task_id> <claude|claude-fake>`. The
     helper starts the pinned claude (or claude-fake) image with the worker's hardening (read-only
     root, all capabilities dropped, no-new-privileges, same limits, `/work` read-only and only
     `/work/out` writable) but `--network none`, no credentials mounted, no proxy variables, and
     entrypoint `/usr/local/bin/relay-build-preview` with no arguments. It uses the worker's
     container name, so cancel and cleanup (`kill <task_id>`) stop it too;
   - macOS: only the fake stand-in (`fake_claude.py --build-preview`, synthetic PNGs) under the task's
     sandbox profile. A real Claude build cannot render on the Mac (no browser) and is refused;
3. limits it to 180 s; a failure, timeout or launch error makes the job `output_invalid` (only
   `relay-build-preview:` messages are shown, otherwise the exit code), a cancel makes it `cancelled`;
4. reads every listed `out/build/` file without following symlinks and records its sha256 and bytes,
   then reads `out/preview/desktop.png` and `mobile.png` the same way, checks each is a complete PNG
   of exactly its viewport size, hashes it and adds it to the draft;
5. re-checks the `out/` tree (`out/preview/` may hold only those two files) and every listed file's
   size and sha256, then validates the full draft. Only then is the job `succeeded`.

A `blocked` build gets no preview run and no screenshots. The manifest of a Gusten task records the
preview step (`build_preview`); in linux-container mode the container policy also records the helper
arguments and inner argv, so a change to either makes inspected manifests stale.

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

- Claude CLI: `claude_argv` passes the worker form of the `gusten_funnel_build_v1` JSON schema
  (`--json-schema`, no screenshots), the Gusten system prompt, `--tools Read,Edit,Write` (no Bash)
  and `--allowedTools` rules `Read(//work/out/build/**)` and `Edit(//work/out/build/**)` (Edit rules
  also cover Write). With `--permission-mode dontAsk` everything else is meant to be denied. Other
  roles keep the tool-free argv. Relay's stream parser re-checks every tool call: only Read/Edit/Write
  with a path under `out/build/`; a Bash call, or Bash in the init event's offered tools, makes the job
  `output_invalid`.
- Container: the root helper starts Claude containers with `--workdir /work`. `/work` stays
  read-only except `/work/out`, the network stays provider-only, credentials stay `/claude-home`.
- Browser: `deploy/vps/Dockerfile.worker` `fetch-browser` stage pins Chrome for Testing
  `chrome-headless-shell` linux64 **156.0.8078.47** (Stable, r1706539), SHA-256
  `0d5acc62c3e213f8c87d3c298d66ffcf9a236d12ea4b9f85318bf85dbc279daa` (zip, 125,799,226 bytes; recorded
  21 Oct 2026 from a download whose MD5 matched the bucket's `x-goog-hash`). A malformed pin or checksum
  mismatch fails the build. The `claude` image installs `deploy/vps/relay-build-preview` (run only by
  the helper's `preview`, never by the worker), which copies `out/build/` (regular files only), serves
  the copy on 127.0.0.1 with busybox httpd (never `file://`), waits until the server answers, turns
  scripts off, sends any other request to a dead proxy and makes every host but 127.0.0.1 unresolvable
  (`MAP * ~NOTFOUND, EXCLUDE 127.0.0.1`: without the EXCLUDE Chromium maps the preview server's own
  address to NOTFOUND and the page never loads). Each capture runs with an empty environment, its own
  profile, home and tmp under the scratch folder, `--disable-dev-shm-usage`, device scale factor 1 and
  `--run-all-compositor-stages-before-draw`, and writes `out/preview/desktop.png` (1440x900) and
  `out/preview/mobile.png` (390x844), then prints each file's sha256 and bytes (for operators; Relay
  re-reads and re-hashes every file itself). `claude-fake` is built from `claude`, so it has the same
  browser and script.
- Staging: `scripts/stage_content_context.py` accepts `role: "gusten"` (skill excerpts for task
  `funnel-build`, at least one `reference`) and reports `worker: "claude"`.

### CLI check (done on the Mac, 21 Oct 2026, Claude Code 2.1.304)

The then-current argv from `claude_argv` (with Bash; Gusten contract, a scratch job folder) was run
against the installed CLI. The image pins 2.1.303, and the argv has since changed, so the check must
be repeated in the image (VPS step 4).
- Logged out, API URL pointed at 127.0.0.1:9: every flag parsed; the init event offered exactly
  `Bash, Edit, Read, StructuredOutput, Write`, no MCP servers, permission mode `dontAsk`.
- One trivial live run (Sonnet, about $0.05): a Write under `out/build/` was allowed; a Write to
  `out/stray.txt` was denied (dontAsk); a Read outside the job folder was denied (`--restricted`);
  `/usr/local/bin/relay-build-preview` was permitted (it then failed: not installed on the Mac).
- Finding: `echo hi` also ran, with no rule allowing it. The CLI auto-allows some read-only Bash
  commands in dontAsk mode, so a Bash rule does not confine Bash, and the parser could only flag a
  command after it had run. **Resolved in code (not yet re-checked against a CLI):** Bash is removed
  from the worker (`--tools Read,Edit,Write`, no Bash rule) and Relay runs `relay-build-preview`
  itself after the worker exits. The new argv was not run against any CLI (no CLI or model calls were
  made for this change); VPS step 4 must confirm the init event offers exactly
  `Edit, Read, StructuredOutput, Write`.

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

    # 3. Install the helper with the new `preview` subcommand (root:root 0755), then update Relay's code
    #    in /opt/metricer-relay/app as usual. Existing inspected manifests go stale (helper hash changed).
    sudo install -m 0755 -o root -g root deploy/vps/relay-worker-run /usr/local/sbin/relay-worker-run
    sudo bash -n /usr/local/sbin/relay-worker-run && echo helper ok

    # 4. Screenshot check through the helper exactly as Relay runs it (as the relay user, network none,
    #    no credentials), on a synthetic page in a scratch task folder.
    T=task_00000000000000000001; D=/srv/metricer-relay/data/tasks/$T
    sudo install -d -m 0700 -o relay -g relay "$D" "$D/out" "$D/out/build"
    printf '<!doctype html><h1>Synthetic</h1><a href="#">Book</a>\n' | sudo -u relay tee "$D/out/build/index.html" >/dev/null
    sudo -u relay sudo -n /usr/local/sbin/relay-worker-run preview "$T" claude; echo "exit $?"   # expect exit 0 and a JSON file list
    sudo file "$D/out/preview/desktop.png" "$D/out/preview/mobile.png"   # expect 1440 x 900 and 390 x 844
    sudo -u relay sudo -n /usr/local/sbin/relay-worker-run preview "$T" claude extra; echo "exit $?"   # expect exit 2 (usage)
    sudo -u relay sudo -n /usr/local/sbin/relay-worker-run preview "$T" codex; echo "exit $?"          # expect exit 2
    sudo rm -rf -- "$D"

    # 5. Claude CLI version and the Gusten argv inside the image (no login, unreachable API URL, network none).
    #    Expect the init event to list tools exactly Edit, Read, StructuredOutput, Write (no Bash), no MCP servers.
    docker run --rm --network none --user 65534:65534 --tmpfs /tmp -e HOME=/tmp -e CLAUDE_CONFIG_DIR=/tmp/c \
      -e ANTHROPIC_BASE_URL=http://127.0.0.1:9 metricer-relay-worker:claude-2.1.303 /usr/local/bin/claude --version
    mkdir -p /tmp/argv-work/out/build && chmod -R 0777 /tmp/argv-work
    cd /opt/metricer-relay/app && sudo /opt/metricer-relay/venv/bin/python - <<'PY'
    import subprocess
    from pathlib import Path
    from metricer_relay.config import RelayConfig
    from metricer_relay.workers.container import inner_argv
    cfg = RelayConfig(data_dir=Path("/tmp/argv-check"), context_root=Path("/tmp"), worker="fake",
                      isolation="linux-container", claude_backend="claude")
    docker = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--user", "65534:65534", "--tmpfs", "/tmp",
              "--mount", "type=bind,src=/tmp/argv-work,dst=/work", "--workdir", "/work",
              "-e", "HOME=/tmp", "-e", "CLAUDE_CONFIG_DIR=/tmp/c", "-e", "CLAUDE_CODE_TMPDIR=/tmp",
              "-e", "ANTHROPIC_BASE_URL=http://127.0.0.1:9", "metricer-relay-worker:claude-2.1.303"]
    r = subprocess.run(docker + inner_argv(cfg, "claude", "gusten_funnel_build_v1"), input=b"Reply ok.",
                       capture_output=True, timeout=120)
    print(r.stdout.decode(errors="replace")[:4000])  # the init event: "tools" must be Edit, Read, StructuredOutput, Write
    PY
    rm -rf /tmp/argv-work

    # 6. Helper readiness and the dedicated login (C1), then the Claude fake validation (C2), which now
    #    also exercises `preview` with the real browser in the claude-fake image.
    sudo /usr/local/sbin/relay-worker-run check claude      # expect claude_auth ok, egress enforce, proxy ready
    sudo /usr/local/sbin/relay-worker-run login claude      # only if claude_auth is not ok

## Still not enabled

Real Gusten runs stay blocked at inspection until Jame enables them in code, after:
- the new argv is re-checked in the image's 2.1.303 (step 5: no Bash offered, file rules still apply);
- the claude images are rebuilt with the browser pin, re-pinned in worker.conf, and the helper's
  `preview` (step 4) produces both PNGs at the right sizes;
- the helper change is deployed and the Claude fake validation (C2) re-run;
- the dedicated Claude login (C1) is in place on the VPS;
- a dispatch policy with `claude_model` and a reviewed `gusten` role is installed;
- GHL editability is checked by a browser validation against a real GHL page (`ghl-acceptance record`).

Today only `[claude] backend = "fake"` runs Gusten, and its build comes from `workers/fake_claude.py`.
