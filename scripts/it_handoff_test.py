"""End-to-end handoff over the authenticated MCP endpoint, acting as Tim (any client token):
submit one synthetic task -> inspect -> start -> poll -> get_result. Then a second client
(`it-ownership-probe`) tries to read Tim's task and job and must be refused.

Tokens are read from files (root-only on the VPS) and never printed. Prints a JSON report.

  python scripts/it_handoff_test.py --url https://relay.metricer.io/mcp \
      --token-file /root/metricer-relay-it/it-operator.token --probe-token-file /root/metricer-relay-it/it-ownership-probe.token
Before the DNS record exists, reach the route through Traefik on this host with
  --url https://127.0.0.1/mcp --host relay.metricer.io --insecure   (Traefik's default certificate)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

SYNTHETIC_IDS = ["russell.instructions.synthetic", "facts.product-audience.synthetic", "ref.injection-sample.synthetic"]
OBJECTIVE = ("Proposed test brief: outline a demo-booking funnel structure for the synthetic product, "
             "for an integration test of the Relay handoff.")


def _token(path: Path) -> str:
    lines = [l.strip() for l in path.read_text().splitlines() if l.strip()]
    if not lines:
        raise SystemExit(f"no token in {path}")
    return lines[-1]


def _client(url: str, token: str, host: str | None, insecure: bool) -> Client:
    headers = {"Authorization": f"Bearer {token}"}
    if host:
        headers["Host"] = host
    return Client(StreamableHttpTransport(url, headers=headers, verify=not insecure))


async def run(a) -> dict:
    tim = _client(a.url, _token(a.token_file), a.host, a.insecure)
    probe = _client(a.url, _token(a.probe_token_file), a.host, a.insecure)
    report: dict = {"url": a.url, "host_header": a.host,
                    "tls": "none (plain http)" if a.url.startswith("http://") else ("not verified" if a.insecure else "verified")}
    async with tim:
        report["tools"] = sorted(t.name for t in await tim.list_tools())
        sub = (await tim.call_tool("submit_task", {
            "relay_opt_in": True, "role_id": "russell", "objective": OBJECTIVE, "context_ids": SYNTHETIC_IDS,
            "output_contract": "russell_strategy_v1", "idempotency_key": a.key})).data
        tid = sub["task_id"]
        insp = (await tim.call_tool("inspect_context", {"task_id": tid})).data
        m = insp["manifest"]
        report["submit"] = {"task_id": tid, "created": sub.get("created")}
        report["inspect"] = {"ready": insp["ready"], "manifest_hash": insp["manifest_hash"],
                             "worker_backend": m.get("worker_backend"), "context_chars": m.get("context_chars"),
                             "labels": sorted({c.get("approval") for c in m.get("contexts", [])}),
                             "isolation": m.get("isolation", {}).get("mechanism")}
        job = (await tim.call_tool("start_job", {"task_id": tid, "manifest_hash": insp["manifest_hash"]})).data
        jid = job["job_id"]
        t0, status = time.monotonic(), None
        while time.monotonic() - t0 < a.timeout:
            status = (await tim.call_tool("get_status", {"job_id": jid})).data
            if status["state"] not in ("starting", "running", "cancelling"):
                break
            await asyncio.sleep(1)
        report["status"] = {k: status.get(k) for k in ("job_id", "state", "elapsed_s", "exit_code", "usage")}
        res = (await tim.call_tool("get_result", {"job_id": jid})).data
        summ = res.get("summary") or {}
        report["result"] = {"state": res.get("state"), "error": res.get("error"),
                            "review_status": res.get("review_status"),
                            "summary_keys": sorted(summ), "review_notice": summ.get("review_notice"),
                            "artifacts": [x.get("path") for x in res.get("artifacts", [])]}
    async with probe:
        refused = {}
        for tool, args in (("inspect_context", {"task_id": tid}), ("start_job", {"task_id": tid, "manifest_hash": insp["manifest_hash"]}),
                           ("get_status", {"job_id": jid}), ("get_result", {"job_id": jid}), ("cancel_job", {"job_id": jid})):
            try:
                await probe.call_tool(tool, args)
                refused[tool] = "NOT REFUSED"
            except ToolError as e:
                refused[tool] = "refused: " + str(e)[:80]
        report["other_client_access"] = refused
    report["passed"] = (report["result"]["state"] == "succeeded"
                        and all(v.startswith("refused") for v in refused.values()))
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--token-file", type=Path, required=True)
    ap.add_argument("--probe-token-file", type=Path, required=True)
    ap.add_argument("--host", help="Host header override (route test before DNS exists)")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification (only with --host, before DNS)")
    ap.add_argument("--key", default=f"it-handoff-{int(time.time())}")
    ap.add_argument("--timeout", type=float, default=120)
    a = ap.parse_args()
    if a.insecure and not a.host:
        ap.error("--insecure is only for the pre-DNS route test with --host")
    report = asyncio.run(run(a))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
