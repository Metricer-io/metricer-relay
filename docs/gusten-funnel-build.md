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
   label, colour and destination, and whether it is a native, GHL-editable button.
4. `get_full_draft` for the complete JSON.
5. `get_build_file(job_id, path, offset=0)` for each listed file, such as `out/build/index.html` or
   `out/preview/desktop.png`. Text comes back in 12,000-character pages. Screenshots come back as an
   image block plus a base64 text block. Check each `sha256` before using a file.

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

## Not enabled

Real Gusten runs are blocked at inspection, with or without provider-only egress, until Jame enables
them. Before that can happen:
- the Claude worker needs file-writing tools inside the job folder;
- it needs a headless browser in `deploy/vps/Dockerfile.worker`;
- `claude_argv` needs to pass the Gusten schema;
- the content dispatcher route needs to accept `gusten` with `claude`.

None of this is in place yet. Today only `[claude] backend = "fake"` runs Gusten, and its build
comes from `workers/fake_claude.py`.
