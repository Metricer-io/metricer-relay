"""Operator-mediated single Claude handoff. The public service never launches a real CLI.

Only a root-owned, task/identity/manifest-bound approval can admit a job. A separate
operator process uses the existing private worker account and publishes its result.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import time
from pathlib import Path

from .config import RelayConfig
from .output import CONTRACT_ID, validate_output
from .snapshot import canonical, sha256

OBJECTIVE = "Using the selected synthetic context, suggest a short funnel structure and list missing information."
CONTEXT_IDS = ["russell.instructions.synthetic", "facts.product-audience.synthetic", "ref.injection-sample.synthetic"]
OWNER_UID = 0
MAX_PACKET = 128_000


def is_handoff(cfg: RelayConfig, task: dict) -> bool:
    return cfg.claude_handoff_dir is not None and task["worker"] == "claude"


def validate_task(task: dict) -> None:
    if (task["role_id"] != "russell" or task["worker"] != "claude"
            or task["objective"] != OBJECTIVE or task["context_ids"] != CONTEXT_IDS
            or task["output_contract"] != CONTRACT_ID):
        raise ValueError("Claude handoff accepts only the fixed synthetic smoke-test task")


def policy(cfg: RelayConfig) -> str:
    return json.dumps({"mechanism": "operator-mediated Claude handoff; endpoint launches no worker",
                       "model": cfg.claude_model,
                       "helper_sha256": sha256(cfg.container_helper.read_bytes()),
                       "helper_config_sha256": sha256(cfg.container_helper_conf.read_bytes()),
                       "handoff_code_sha256": sha256(Path(__file__).read_bytes()),
                       "authorization": "root-owned approval for this exact caller, task and manifest; consumed once"},
                      sort_keys=True)


def _trusted_dir(p: Path, owner: int) -> None:
    s = p.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != owner or s.st_mode & 0o022:
        raise ValueError("handoff directory must be operator-owned, not a symlink or writable by others")


def read_packet(root: Path, task_id: str, name: str, *, owner: int | None = None) -> dict:
    # No caller-supplied path components; names are internal constants.
    import re
    if not re.fullmatch(r"task_[0-9a-f]{20}", task_id) or name not in ("approval.json", "armed.json", "result.json"):
        raise ValueError("invalid handoff packet")
    owner = OWNER_UID if owner is None else owner
    # Check every ancestor, not just the leaf (a renamed writable parent defeats leaf checks).
    for p in (root, root / task_id):
        _trusted_dir(p, owner)
    for p in root.parents:
        st = p.lstat()
        # A root-owned sticky temporary parent cannot rename another owner's child.
        sticky_root = st.st_uid == 0 and bool(st.st_mode & stat.S_ISVTX)
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, owner)
                or (st.st_mode & 0o022 and not sticky_root)):
            raise ValueError("unsafe handoff ancestor")
    fd = os.open(root / task_id / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != owner or s.st_mode & 0o022 or s.st_size > MAX_PACKET:
            raise ValueError("unsafe handoff packet")
        raw = os.read(fd, MAX_PACKET + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_PACKET:
        raise ValueError("oversize handoff packet")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid handoff packet")
    return data


def approval(cfg: RelayConfig, task: dict, manifest_hash: str, *, starting: bool = True) -> dict:
    validate_task(task)
    root = cfg.claude_handoff_dir
    assert root is not None
    a = read_packet(root, task["id"], "approval.json")
    if (a.get("task_id") != task["id"] or a.get("caller") != task["caller"]
            or a.get("manifest_hash") != manifest_hash or a.get("model") != cfg.claude_model
            or a.get("endpoint_policy_sha256") != sha256(policy(cfg).encode())
            or a.get("mode") not in ("fake", "claude")):
        raise ValueError("handoff approval does not match this caller, task, manifest, model or deployment")
    if a["mode"] == "claude" and not task["caller"].startswith("oauth:"):
        raise ValueError("real handoff requires an approved OAuth client")
    if starting:
        armed = read_packet(root, task["id"], "armed.json")
        if armed.get("approval_sha256") != sha256(canonical(a)) or armed.get("expires_at", 0) <= time.time():
            raise ValueError("handoff is not armed or its authorization expired")
        if (root / task["id"] / "spent").exists():
            raise ValueError("handoff authorization was already consumed")
    return a


async def receive(svc, job_id: str, task: dict, snapshot, ws: Path, cancel: asyncio.Event) -> None:
    """Await only the operator's authenticated result; never spawn a child from HTTP."""
    start = time.monotonic()
    svc.store.update_job(job_id, state="running", started_at=time.time())
    try:
        a = approval(svc.cfg, task, snapshot.manifest_hash, starting=False)
        while time.monotonic() - start < svc.cfg.limits.timeout_s:
            if cancel.is_set():
                svc.store.finish_job(job_id, "cancelled", error="cancelled; operator runner will stop its worker")
                return
            try:
                r = read_packet(svc.cfg.claude_handoff_dir, task["id"], "result.json")
            except FileNotFoundError:
                await asyncio.sleep(0.1)
                continue
            if r.get("approval_sha256") != sha256(canonical(a)):
                raise ValueError("operator result belongs to another approval")
            if r.get("state") != "succeeded":
                svc.store.finish_job(job_id, "failed", error="operator worker failed; review operator evidence", usage=r.get("usage", "unknown"))
                return
            raw = json.dumps(r["strategy"]).encode()
            out = validate_output(raw, CONTEXT_IDS, svc.cfg.limits.max_output_bytes)
            if a["mode"] == "claude" and r.get("model") != a["model"]:
                raise ValueError("worker reported an unexpected model")
            (ws / "out" / "strategy.json").write_text(out.model_dump_json(indent=2))
            from .service import _summary
            svc.store.finish_job(job_id, "succeeded", exit_code=0, usage=r.get("usage", "unknown"),
                                 result={"summary": _summary(out, svc.cfg.limits.max_summary_chars),
                                         "model": r.get("model"), "artifacts": svc._artifacts(ws),
                                         "notes": ["Operator-mediated handoff; " + ("fake worker, usage is synthetic" if a["mode"] == "fake" else "real Claude worker; subscription allowance") ]})
            return
        svc.store.finish_job(job_id, "timed_out", error="operator handoff exceeded 300 seconds; not retried")
    except (OSError, ValueError, KeyError) as e:
        svc.store.finish_job(job_id, "failed", error="invalid or unavailable operator handoff result")
    finally:
        svc._cancel.pop(job_id, None)
