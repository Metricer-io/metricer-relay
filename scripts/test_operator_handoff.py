"""Root-only public MCP -> operator -> private FAKE Claude -> MCP plumbing validation.

Never arms a real run. Operator credentials stay in existing root-only token files.
"""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from it_handoff_test import _client, _token
from metricer_relay.handoff import CONTEXT_IDS, OBJECTIVE


async def main():
    if os.geteuid() != 0:
        raise SystemExit("run in root's own VPS session")
    operator = [sys.executable, "-I", "-m", "metricer_relay.handoff_operator"]
    token = Path("/root/metricer-relay-it/it-operator.token")
    root = Path("/var/lib/metricer-relay/handoffs")
    async with _client("https://relay.metricer.io/mcp", _token(token), None, False) as c:
        from time import time
        sub = (await c.call_tool("submit_task", {"relay_opt_in": True, "role_id": "russell", "worker": "claude",
               "objective": OBJECTIVE, "context_ids": CONTEXT_IDS, "output_contract": "russell_strategy_v1",
               "idempotency_key": f"operator-fake-{int(time())}"})).data
        tid = sub["task_id"]
        insp = (await c.call_tool("inspect_context", {"task_id": tid})).data
        assert insp["ready"] and "operator-once" in insp["manifest"]["worker_backend"]
        p = await asyncio.create_subprocess_exec(*operator, "prepare", "--task-id", tid, "--caller", "it-operator",
                    "--manifest-hash", insp["manifest_hash"], "--mode", "fake", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(p.communicate(), timeout=40)
        if p.returncode:
            raise RuntimeError("fake preparation failed: " + err.decode()[:1000])
        prep = json.loads(out)
        assert prep["mode"] == "fake"
        proc = await asyncio.create_subprocess_exec(*operator, "run", "--task-id", tid,
                    "--approval-sha", prep["approval_sha256"], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            for _ in range(100):
                if (root / tid / "armed.json").exists(): break
                if proc.returncode is not None: break
                await asyncio.sleep(0.1)
            job = (await c.call_tool("start_job", {"task_id": tid, "manifest_hash": insp["manifest_hash"]})).data
            out, err = await asyncio.wait_for(proc.communicate(), timeout=60)
            if proc.returncode:
                raise RuntimeError("fake coordinator failed: " + err.decode()[:1000])
            for _ in range(100):
                st = (await c.call_tool("get_status", {"job_id": job["job_id"]})).data
                if st["state"] not in ("starting", "running", "cancelling"): break
                await asyncio.sleep(0.1)
            res = (await c.call_tool("get_result", {"job_id": job["job_id"]})).data
            assert res["state"] == "succeeded", res
            assert (root / tid / "spent").is_file()
            assert prep["mode"] == "fake"
            print(json.dumps({"passed": True, "mode": "fake, no model call", "task_id": tid,
                              "job_id": job["job_id"], "approval_sha256": prep["approval_sha256"],
                              "result": res}, indent=2))
        finally:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()


asyncio.run(main())
