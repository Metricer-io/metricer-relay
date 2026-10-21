"""Private content dispatcher: runs reviewed real-text content jobs posted by the public endpoint.

Runs as the worker account (`relay`), never as root and never behind HTTP or OAuth:
  python -I -m metricer_relay.content_dispatcher serve --config /srv/metricer-relay/relay.content.toml

One request at a time, in order. Each request is claimed once (never retried) and must match the
root-owned policy exactly: Tim's OAuth caller, role, reviewed context files and hashes, contract,
policy version, and a fresh timestamp. Before any launch: allowance left (total and per UTC day),
the helper's readiness checks all passing, provider-only egress in enforce mode with the pinned
proxy ready, and the dedicated Codex login using ChatGPT (no API key). The run itself is the
existing bounded pipeline: one job, 300 s cap, no tools, validated output. The result packet carries
the validated draft and its SHA-256; the endpoint validates it again and checks the hash.

Gusten (role gusten, worker claude) uses the same admission with the Claude family's readiness
(enforce-mode egress, proxy, dedicated Claude login) and the confined build tools. Before the result
packet, each listed build file and screenshot is copied to outbox/<task_id>.files/ (see
dispatch.export_build_files). Real Gusten runs stay blocked at inspection (snapshot.py).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from . import dispatch
from .config import RelayConfig, load_config
from .content import BUILD_ROLE_CONTRACTS, GustenBuild
from .snapshot import sha256

REQUEST_KEYS = {"task_id", "job_id", "caller", "role_id", "objective", "context_ids", "output_contract",
                "manifest_hash", "policy_sha256", "created_at"}
MAX_REQUEST_AGE_S = 900
RUN_WAIT_S = 310  # the worker's own cap is 300 s


class Dispatcher:
    def __init__(self, cfg: RelayConfig, *, readiness=None, now=time.time):
        if cfg.content_dispatch_dir is None or cfg.content_policy is None or cfg.worker != "codex":
            raise ValueError("not a content dispatcher configuration ([dispatch] with worker = 'codex')")
        self.cfg, self.box, self.now = cfg, cfg.content_dispatch_dir, now
        self.readiness = readiness or self._readiness
        self.state = self.box / "state"

    # --- bookkeeping ---------------------------------------------------------------------------
    def pending(self) -> list[str]:
        names = sorted(p.name[:-5] for p in (self.box / "inbox").glob("task_*.json"))
        return [t for t in names if dispatch.TASK_RE.fullmatch(t) and not (self.state / "spent" / t).exists()]

    def _launches(self) -> list[float]:
        out = []
        for p in (self.state / "launched").glob("task_*"):
            try:
                out.append(float(p.read_text().strip()))
            except (OSError, ValueError):
                out.append(float("inf"))  # unreadable markers still count
        return out

    def allowance_problem(self, pol: dispatch.Policy) -> str | None:
        from .usage_policy import allowance_problem, has_run_cap
        if not has_run_cap(pol.raw):
            return None  # Still retain every launch/spent marker; do not scan unbounded history.
        runs = self._launches()
        today = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        used_today = sum(1 for t in runs if t == float("inf") or time.strftime("%Y-%m-%d", time.gmtime(t)) == today)
        return allowance_problem(pol.raw, len(runs), used_today)

    def check_request(self, tid: str, pol: dispatch.Policy) -> tuple[dict, str]:
        inbox = self.box / "inbox"
        dispatch._trusted_dirs(inbox, pol.raw["endpoint_uid"])
        raw = dispatch._owned_file(inbox / f"{tid}.json", pol.raw["endpoint_uid"], dispatch.MAX_PACKET)
        req = json.loads(raw)
        if not isinstance(req, dict) or set(req) != REQUEST_KEYS or req["task_id"] != tid:
            raise ValueError("malformed request")
        role = req["role_id"]
        if (req["caller"] != pol.caller or role not in pol.raw["roles"] or req["context_ids"] != pol.context_ids(role)
                or req["output_contract"] != dispatch.ROUTE_CONTRACTS[role] or req["policy_sha256"] != pol.sha256):
            raise ValueError("request does not match the reviewed policy (caller, role, contexts, contract or policy version)")
        if dispatch.route_worker(role) == "claude" and self.cfg.claude_backend == "off":
            raise ValueError("this dispatcher has no Claude worker ([claude] backend is off)")
        if not isinstance(req["objective"], str) or not 0 < len(req["objective"].strip()) <= self.cfg.limits.max_objective_chars:
            raise ValueError("objective missing or too long")
        if not isinstance(req["created_at"], (int, float)) or not 0 <= self.now() - req["created_at"] <= MAX_REQUEST_AGE_S:
            raise ValueError("request is stale; ask for a new task")
        return req, sha256(raw)

    def _readiness(self, family: str = "codex") -> list[str]:
        from .workers.container import helper_check
        if dispatch.egress_mode(self.cfg) != "enforce":
            return ["provider-only egress is not in enforce mode"]
        checks = helper_check(self.cfg, family)
        p = "container_claude_" if family == "claude" else "container_"  # the helper prefixes Claude results
        problems = [f"{k}: {v.get('detail', '')}"[:200] for k, v in checks.items() if not v.get("ok")]
        if not checks:
            problems.append("helper readiness check did not answer")
        if not checks.get(p + "egress_mode", {}).get("detail", "").startswith("enforce"):
            problems.append("helper does not report enforce-mode egress")
        if not checks.get(p + "egress_proxy", {}).get("ok"):
            problems.append("egress proxy is not ready")
        if family == "claude":
            if not checks.get(p + "auth", {}).get("ok"):
                problems.append("the dedicated Claude login is not in place (relay-worker-run login claude)")
        elif "ChatGPT" not in checks.get("container_codex_auth", {}).get("detail", ""):
            problems.append("the dedicated Codex login is not a ChatGPT subscription login; no API-key fallback")
        return problems

    def _mark(self, kind: str, tid: str, text: str) -> None:
        d = self.state / kind
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        dispatch.write_new(d / tid, text.encode())

    # --- one request -----------------------------------------------------------------------------
    async def handle(self, tid: str) -> dict | None:
        try:
            self._mark("spent", tid, f"{self.now()}\n")  # claimed once: never retried, even on failure
        except FileExistsError:
            return None
        result: dict = {"task_id": tid, "state": "failed", "request_sha256": None}
        try:
            pol = dispatch.load_policy(self.cfg.content_policy, now=self.now())
            req, result["request_sha256"] = self.check_request(tid, pol)
            problem = self.allowance_problem(pol)
            if problem:
                raise ValueError(problem)
            problems = self.readiness(dispatch.route_worker(req["role_id"]))
            if problems:
                raise ValueError("not ready, nothing launched: " + "; ".join(problems))
            result.update(await self._run(tid, req, pol))
        except Exception as e:  # report, never retry
            result["error"] = f"{type(e).__name__}: {e}"[:500]
        dispatch._trusted_dirs(self.box / "outbox", os.geteuid())
        dispatch.write_new(self.box / "outbox" / f"{tid}.json", result)
        return result

    async def _run(self, tid: str, req: dict, pol: dispatch.Policy) -> dict:
        from .service import TaskService
        svc = TaskService(self.cfg)  # takes the data folder lock: one relay process, one job
        caller = dispatch.DISPATCH_CALLER_PREFIX + tid
        worker = dispatch.route_worker(req["role_id"])
        try:
            sub = svc.submit_task(relay_opt_in=True, role_id=req["role_id"], worker=worker, objective=req["objective"],
                                  context_ids=req["context_ids"], output_contract=req["output_contract"],
                                  idempotency_key=f"dispatch-{tid}", caller=caller)
            m = svc.inspect_context(sub["task_id"], caller)
            if not m["ready"]:
                raise ValueError("private manifest blocked: " + "; ".join(m["manifest"]["problems"])[:400])
            if worker == "codex":
                # Metadata-only account check needs the helper's confined workspace too.
                probe_ws = svc.workspace(sub["task_id"])
                (probe_ws / "out").mkdir(parents=True, mode=0o700, exist_ok=True)
                from .images.provider import subscription_readiness
                await subscription_readiness(self.cfg.container_helper, self.cfg.container_helper_conf, sub["task_id"], pol.model)
            self._mark("launched", tid, f"{self.now()}\n")  # counts against the allowance from here on
            job = await svc.start_job(sub["task_id"], m["manifest_hash"], caller)
            deadline = time.monotonic() + RUN_WAIT_S
            while time.monotonic() < deadline:
                if svc.store.get_job(job["job_id"])["state"] not in ("starting", "running", "cancelling"):
                    break
                if (self.box / "inbox" / f"{tid}.cancel").exists():
                    await svc.cancel_job(job["job_id"], caller)
                    break
                await asyncio.sleep(0.5)
            j = svc.store.get_job(job["job_id"])
            out = {"state": j["state"], "usage": j["usage"] or "unknown", "model": (j["result"] or {}).get("model"),
                   "private_task_id": sub["task_id"], "private_job_id": j["id"],
                   "private_manifest_hash": m["manifest_hash"], "prompt_sha256": m["manifest"]["prompt_sha256"]}
            if j["state"] != "succeeded":
                out["error"] = (j["error"] or j["state"])[:500]
                return out
            want = (j["result"] or {}).get("full_draft_sha256")
            fd = os.open(svc.workspace(sub["task_id"]) / "out" / "strategy.json", os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                draft = f.read(4 * self.cfg.limits.max_output_bytes + 1)
            if sha256(draft) != want:
                raise ValueError("validated draft changed before delivery")
            if req["role_id"] in BUILD_ROLE_CONTRACTS:  # files first: the packet below marks the delivery complete
                dispatch._trusted_dirs(self.box / "outbox", os.geteuid())
                out["build_bytes"] = dispatch.export_build_files(self.cfg, tid, svc.workspace(sub["task_id"]),
                                                                 GustenBuild.model_validate_json(draft))
            out.update(draft=json.loads(draft), draft_sha256=want)
            return out
        finally:
            await svc.aclose()

    async def serve(self, poll_s: float = 1.0) -> None:
        while True:
            for tid in self.pending():
                await self.handle(tid)
            if self.cfg.image_policy is not None:
                from .images.dispatcher import ImageDispatcher
                images = ImageDispatcher(self.cfg, self.cfg.image_policy)
                for image_id in images.pending():
                    await images.handle(image_id)
            await asyncio.sleep(poll_s)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["serve", "once"])
    ap.add_argument("--config", type=Path, required=True)
    a = ap.parse_args()
    cfg = load_config(a.config)
    pol = dispatch.load_policy(cfg.content_policy)
    if os.geteuid() == 0 or os.geteuid() != pol.raw["dispatcher_uid"]:
        raise ValueError("the dispatcher runs only as the policy's dispatcher account, never as root")
    d = Dispatcher(cfg)
    if a.action == "serve":
        asyncio.run(d.serve())
    else:
        async def once():
            for tid in d.pending()[:1]:
                print(json.dumps({k: v for k, v in (await d.handle(tid) or {}).items() if k != "draft"}))
        asyncio.run(once())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as e:
        print("Dispatcher refused:", str(e), file=sys.stderr)
        sys.exit(1)
