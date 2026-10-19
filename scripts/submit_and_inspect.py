"""Submit ONE opted-in task and inspect it. Never starts a job or calls a provider.

    .venv/bin/python scripts/submit_and_inspect.py --config relay.russell.toml --caller local-operator \
        --key russell-v1-real-001 --ids russell-role,ctx-product,... --objective "..." \
        --expect-prompt-sha <sha256 of the reviewed preview> --out-dir <dir>

Prints the task id and manifest hash for scripts/run_inspected_task.py, and checks that the
prompt is byte-for-byte the one that was reviewed.
"""

import argparse
import json
import sys
from pathlib import Path

from metricer_relay.config import load_config
from metricer_relay.service import RelayError, TaskService


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--caller", default="local-operator")
    ap.add_argument("--worker", default="codex", choices=("codex", "claude"))
    ap.add_argument("--key", required=True, help="idempotency key")
    ap.add_argument("--ids", required=True)
    ap.add_argument("--objective", required=True)
    ap.add_argument("--expect-prompt-sha", help="sha256 of a reviewed preview; omit when there is none")
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()

    svc = TaskService(load_config(a.config))
    try:
        sub = svc.submit_task(relay_opt_in=True, role_id="russell", worker=a.worker, objective=a.objective,
                              context_ids=[i.strip() for i in a.ids.split(",") if i.strip()],
                              output_contract="russell_strategy_v1", idempotency_key=a.key, caller=a.caller)
        insp = svc.inspect_context(sub["task_id"], a.caller)
        prompt = svc._snapshot(svc.store.get_task(sub["task_id"])).prompt
    except RelayError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    finally:
        svc.close()

    m = insp["manifest"]
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    (a.out_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    matches = None if a.expect_prompt_sha is None else m["prompt_sha256"] == a.expect_prompt_sha
    print(json.dumps({
        "task_id": sub["task_id"], "created": sub["created"], "manifest_hash": insp["manifest_hash"],
        "ready": insp["ready"], "problems": m["problems"], "context_chars": m["context_chars"],
        "prompt_sha256": m["prompt_sha256"], "matches_reviewed_preview": matches,
    }, indent=2))
    return 0 if insp["ready"] and matches is not False else 1


if __name__ == "__main__":
    sys.exit(main())
