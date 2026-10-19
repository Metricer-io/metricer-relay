"""Start ONE job for an already inspected task and wait for it. Used for the Stage B test.

    .venv/bin/python scripts/run_inspected_task.py --config relay.toml --caller OWNER TASK_ID MANIFEST_HASH

OWNER is the client id that submitted the task (tasks are visible only to their owner).

With worker = "codex" this makes one real, metered Codex run. Run it only when authorized.
"""

import argparse
import asyncio
import json
from pathlib import Path

from metricer_relay.config import load_config
from metricer_relay.service import TaskService


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, default=Path("relay.toml"))
    ap.add_argument("--caller", default="local-operator", help="client id that submitted the task")
    ap.add_argument("task_id")
    ap.add_argument("manifest_hash")
    a = ap.parse_args()
    cfg = load_config(a.config)
    svc = TaskService(cfg)
    try:
        job = await svc.start_job(a.task_id, a.manifest_hash, a.caller)
        print("started", job["job_id"], flush=True)
        await svc.wait(job["job_id"], a.caller, timeout=cfg.limits.timeout_s + 30)
        print(json.dumps(svc.get_result(job["job_id"], a.caller), indent=2))
    finally:
        await svc.aclose()


asyncio.run(main())
