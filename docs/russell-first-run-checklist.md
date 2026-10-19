# Russell first real run: checklist (prepared 19 Oct 2026, NOT executed)

Run all commands from `~/code/metricer-relay`. Steps marked **Jame** need you. Nothing below has been run except the read-only checks noted as "current state".

The reviewed prompt is `contexts/russell-v1/review-v3/prompt-preview.md`: 17,658 chars, sha256 `65ffd634ae70540efd9026b2bb7e275bc6b9c3fccae1c76dd67bee79ee0ccb3c`, context 15,604 of 16,000.

## 1. Dedicated Codex login (Jame, own terminal)

```sh
mkdir -p ~/.metricer-relay/codex-home && chmod 700 ~/.metricer-relay ~/.metricer-relay/codex-home
CODEX_HOME=~/.metricer-relay/codex-home /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex login
```

This folder is the only home the sandboxed worker can reach. Your normal `~/.codex` (session history, other projects) stays out of reach.

## 2. Readiness (local checks only, no provider call)

```sh
.venv/bin/python -m metricer_relay --config relay.russell.toml readiness
```

Every check must be `true`: data_dir, context_registry, codex_home, sandbox_denies_outside_read, sandbox_allows_workspace, codex_version, codex_auth ("logged in ... inside the sandbox"), orphan_workers.

Current state (19 Oct): `ready: false`. codex_home is missing and codex_auth is not logged in; all other checks pass. The registry check reports "status draft; inspection only".

## 3. Decide before approving (Jame)

- The role file's line 3 says "Status: DRAFT ... Not approved." and is part of the reviewed prompt. Keep it as reviewed, or remove it. Removing it changes the hash, and the preview must then be regenerated to get a new expected prompt sha.
- Open questions stay open in this run, by design. Russell lists the CTA and pricing under missing inputs.

## 4. Approve exactly these five files (Jame)

Check the hashes first. They must match:

```sh
shasum -a 256 contexts/russell-v1/{russell-role,ctx-product,ctx-audience,ctx-claims,ctx-web-structure}.md
# f3acfbf7ce28d5afc1eba71e4f5b2d0508a4c717cef59514314965644562c1fd  russell-role.md
# cd6c05bf4820f0e5c82452d7daa0abc3634115c72b0deeedbc4ed5ddb1713243  ctx-product.md
# 5b3e0c4e8a1a9be4c30ad0277b5a05636d1845f1dcc3e470b8347356c180114c  ctx-audience.md
# f1137f52ff874c47cdf15e954e680deb3afba962b4b2b927f366ec0e7fa78aff  ctx-claims.md
# 7f584a282a79a79ef27ad9cfa7fef04c07e3179eaa8f4964992f70c6e15bf26a  ctx-web-structure.md
```

Then edit `contexts/russell-v1/registry.toml`:
- set `status = "approved"`;
- for the five entries above, change `approval = "unreviewed"` to `approval = "approved"`;
- leave `ctx-voice`, `ctx-benefits` and `canary-unrelated` as `unreviewed`. They are not selected.

## 5. Submit and inspect (no provider call)

```sh
.venv/bin/python scripts/submit_and_inspect.py --config relay.russell.toml --caller local-operator \
  --key russell-v1-real-001 \
  --ids russell-role,ctx-product,ctx-audience,ctx-claims,ctx-web-structure \
  --objective "draft a funnel structure with the conversion action undecided." \
  --expect-prompt-sha 65ffd634ae70540efd9026b2bb7e275bc6b9c3fccae1c76dd67bee79ee0ccb3c \
  --out-dir data-russell/inspect-001
```

It must print `"ready": true`, `"problems": []` and `"matches_reviewed_preview": true` (exit 0). Note the `task_id` and `manifest_hash`. Review `data-russell/inspect-001/manifest.json`.

Current state: the same command against the draft package was refused at submit ("unreviewed instructions or skills cannot be used"). That is expected.

## 6. The paid run (only after Jame's explicit go-ahead)

One metered Codex call with a 300 s cap. There are no retries, and the worker runs inside the sandbox:

```sh
.venv/bin/python scripts/run_inspected_task.py --config relay.russell.toml --caller local-operator \
  <task_id from step 5> <manifest_hash from step 5>
```

The result is a draft for Russell/Jame review. Artifacts go in `data-russell/tasks/<task_id>/out/`. If it fails, nothing is retried. Read the error and the `stderr_tail.txt` before submitting a new task.
