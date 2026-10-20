"""Manual root coordinator for one reviewed handoff. Not exposed through MCP or sudo.

prepare creates an unarmed review pack and a private worker task; run arms one
approval, waits for Tim's start, consumes it, runs the private worker once, and
publishes a bounded result. A real run also needs the Claude fake validation to match this
deployment and claims a global one-time lock. Existing real-smoke locks are never changed.
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import pwd
import threading
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

from . import handoff
from .config import load_config
from .snapshot import canonical, sha256, write_workspace

PYTHON = "/opt/metricer-relay/venv/bin/python"
MAIN_CONFIG = Path("/srv/metricer-relay/relay.claude.toml")
IT_CONFIG = Path("/srv/metricer-relay-it/relay.it.toml")
COMMON = Path("/opt/metricer-relay/app/deploy/vps/common.sh")
# Root-owned checkpoint folder shared with the real-smoke locks. This module only ever creates its
# own one-time lock there; checkpoint3-real-run.started and checkpoint3-claude-real-run.started
# are never created, changed or removed here.
CKPT_DIR = Path("/var/lib/metricer-relay/checkpoints")
LIVE_HANDOFF_LOCK = "checkpoint3-grokbot-claude-handoff.started"


def packet(path: Path, value: dict) -> None:
    data = canonical(value)
    if len(data) > handoff.MAX_PACKET:
        raise ValueError("packet too big")
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    os.fchmod(fd, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def deployment() -> str:
    # Static command and root-owned installed file; no client strings enter a shell.
    r = subprocess.run(["/bin/bash", "-c", f'set -e; source {COMMON}; fingerprint'],
                       capture_output=True, check=True, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    return sha256(r.stdout + MAIN_CONFIG.read_bytes() + IT_CONFIG.read_bytes()
                  + Path(__file__).read_bytes() + Path(handoff.__file__).read_bytes())


def database(cfg, sql, args):
    with sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True) as c:
        c.row_factory = sqlite3.Row
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def source_task(cfg, tid, caller, mh):
    t = database(cfg, "SELECT * FROM tasks WHERE id=? AND caller=?", (tid, caller))
    m = database(cfg, "SELECT * FROM manifests WHERE hash=? AND task_id=?", (mh, tid))
    if not t or not m or m["blocked"] or database(cfg, "SELECT id FROM jobs WHERE task_id=?", (tid,)):
        raise ValueError("task must belong to this client, be inspected and have no job")
    t["context_ids"] = json.loads(t["context_ids"])
    handoff.validate_task(t)
    # Rebuild without taking the running server's database lock or altering its state.
    from .service import TaskService
    unbound = object.__new__(TaskService)
    unbound.cfg = cfg
    s = unbound._snapshot(t)
    if s.blocked or not s.manifest["package"]["synthetic"] or s.manifest_hash != mh:
        raise ValueError("inspection is stale or context is not synthetic")
    return t, s


def child_command(action: str, request: Path) -> list[str]:
    return ["/usr/sbin/runuser", "-u", "relay", "--", PYTHON, "-I", "-m",
            "metricer_relay.handoff_operator", action, "--request", str(request)]


def child_json(action, request):
    r = subprocess.run(child_command(action, request), capture_output=True, timeout=30,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    if r.returncode or len(r.stdout) > handoff.MAX_PACKET:
        raise ValueError("private worker preparation failed; inspect locally without printing secrets")
    return json.loads(r.stdout)


def prepare(cfg, tid, caller, mh, mode):
    if mode == "claude" and not caller.startswith("oauth:"):
        raise ValueError("real handoff requires the authenticated OAuth client's identity")
    t, s = source_task(cfg, tid, caller, mh)
    root = cfg.claude_handoff_dir
    if root is None:
        raise ValueError("operator mailbox not configured")
    root.mkdir(mode=0o755, parents=True, exist_ok=True)
    handoff._trusted_dir(root, 0)
    d = root / tid
    d.mkdir(mode=0o755)  # Never overwrite an earlier preparation/authorization.
    os.chmod(d, 0o755)
    write_workspace(d / "review", s)
    os.chmod(d / "review", 0o755)
    a = {"task_id": tid, "caller": caller, "manifest_hash": mh, "model": cfg.claude_model,
         "endpoint_policy_sha256": sha256(handoff.policy(cfg).encode()), "mode": mode,
         "deployment": deployment(), "prompt_sha256": s.manifest["prompt_sha256"],
         "worker_config_sha256": sha256(MAIN_CONFIG.read_bytes()), "created_at": time.time(),
         "task": t}
    packet(d / "request.json", a)
    worker = child_json("child-prepare", d / "request.json")
    if worker["prompt_sha256"] != a["prompt_sha256"] or worker["model"] != a["model"]:
        raise ValueError("private worker prompt/model differs from the reviewed endpoint task")
    a["private"] = worker
    packet(d / "review" / "private-manifest.json", worker["manifest"])
    packet(d / "approval.json", a)
    print(json.dumps({"status": "prepared, NOT armed", "task_id": tid, "mode": mode,
                      "model": a["model"], "prompt_sha256": a["prompt_sha256"],
                      "review_directory": str(d / "review"), "approval_sha256": sha256(canonical(a))}, indent=2))


def check_deployment(a):
    if a["deployment"] != deployment() or a["worker_config_sha256"] != sha256(MAIN_CONFIG.read_bytes()):
        raise ValueError("deployment changed; prepare a new task and review")


def require_claude_validation() -> None:
    """The Claude fake-validation record must match this exact deployment (the same root-owned
    record and fingerprint check that real-smoke.sh uses). Static command; no client strings."""
    r = subprocess.run(["/bin/bash", "-c", f'set -e; source {COMMON}; require_checkpoint2 "$CKPT2_CLAUDE"'],
                       capture_output=True, text=True, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    if r.returncode != 0:
        detail = " ".join((r.stderr or r.stdout).split())[-300:]
        raise ValueError(f"Claude fake validation does not match this deployment; run validate-fake.sh claude first ({detail})")


def live_handoff_used() -> bool:
    return os.path.lexists(CKPT_DIR / LIVE_HANDOFF_LOCK)


def claim_live_handoff(tid: str, approval_sha: str) -> None:
    """Global one-time lock: at most one real Grokbot-to-Claude handoff ever, whatever was prepared."""
    st = CKPT_DIR.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != handoff.OWNER_UID or st.st_mode & 0o022:
        raise ValueError(f"{CKPT_DIR} must be a root-owned folder not writable by others")
    try:
        fd = os.open(CKPT_DIR / LIVE_HANDOFF_LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        raise ValueError("the one live Grokbot-to-Claude handoff has already been used; no second run") from None
    with os.fdopen(fd, "w") as f:
        f.write(f"task={tid}\napproval_sha256={approval_sha}\nstarted_at={time.time()}\n")
        f.flush()
        os.fsync(f.fileno())


def consume(d: Path):
    # Global gate is held by run(); O_EXCL permanently spends this approval even on failure.
    fd = os.open(d / "spent", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(f"{time.time()}\n")
        f.flush()
        os.fsync(f.fileno())


def stop_private(a, proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait()
    # Fixed launcher and task id from the root-owned preparation; credentials never go to the endpoint.
    subprocess.run(["/usr/local/sbin/relay-worker-run", "kill", a["private"]["task_id"]],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True)


def run(cfg, tid, expected_sha, approve_real):
    root = cfg.claude_handoff_dir
    if root is None:
        raise ValueError("operator mailbox not configured")
    d = root / tid
    a = handoff.read_packet(root, tid, "approval.json")
    if sha256(canonical(a)) != expected_sha:
        raise ValueError("approval hash differs from the reviewed pack")
    if a["mode"] == "claude" and not approve_real:
        raise ValueError("real run requires --approve-one-real-run after Jame's explicit approval")
    check_deployment(a)
    if a["mode"] == "claude":
        if live_handoff_used():
            raise ValueError("the one live Grokbot-to-Claude handoff has already been used; no second run")
        require_claude_validation()
        status = child_json("child-check", d / "approval.json")
        if not status.get("subscription_login"):
            raise ValueError("Claude subscription login not confirmed; no API billing fallback")
    # One operator runner globally; a crash fails closed because armed/spent files are not removed.
    lockfd = os.open(root / "operator.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (d / "armed.json").exists() or (d / "spent").exists():
            raise ValueError("approval already armed/consumed; never re-arm or retry")
        packet(d / "armed.json", {"approval_sha256": expected_sha, "expires_at": time.time() + 600})
        print("ARMED for 10 minutes; Tim may start this exact inspected task once.", flush=True)
        until = time.monotonic() + 600
        job = None
        while time.monotonic() < until:
            job = database(cfg, "SELECT * FROM jobs WHERE task_id=?", (tid,))
            if job:
                break
            time.sleep(0.2)
        if (not job or job["caller"] != a["caller"] or job["manifest_hash"] != a["manifest_hash"]
                or job["state"] not in ("starting", "running")):
            raise ValueError("no matching active request before expiry; no worker launched")
        check_deployment(a)
        if a["mode"] == "claude":
            require_claude_validation()
            claim_live_handoff(tid, expected_sha)  # before launch; spent even if the run then fails
        consume(d)
        proc = None
        # Ctrl-C/service termination must also clean up the private worker container.
        def interrupted(_signum, _frame):
            raise InterruptedError("operator stopped the one-shot runner")
        previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)} if threading.current_thread() is threading.main_thread() else {}
        result = {"state": "failed", "approval_sha256": expected_sha}
        try:
            # Output is bounded by the child, also checked before root parses it; disk log only, no chat secrets.
            with (d / "child-output.json").open("xb") as out, (d / "child-error.log").open("xb") as err:
                proc = subprocess.Popen(child_command("child-run", d / "approval.json"), stdout=out, stderr=err,
                                        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, cwd="/")
                deadline = time.monotonic() + 300
                while proc.poll() is None:
                    current = database(cfg, "SELECT state FROM jobs WHERE id=?", (job["id"],))
                    if (not current or current["state"] not in ("starting", "running")
                            or time.monotonic() >= deadline or (d / "child-output.json").stat().st_size > handoff.MAX_PACKET):
                        raise ValueError("request cancelled, timed out or output exceeded its bound")
                    time.sleep(0.2)
            raw = (d / "child-output.json").read_bytes()
            if proc.returncode or len(raw) > handoff.MAX_PACKET:
                raise ValueError("private worker failed")
            result.update(json.loads(raw))
        finally:
            try:
                stop_private(a, proc)
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
                packet(d / "result.json", result)
        print("One-shot result published; authorization consumed. No retry.")
    finally:
        os.close(lockfd)


async def child(action: str, request: Path):
    from .service import TaskService
    a = json.loads(request.read_text())
    cfg = load_config(MAIN_CONFIG)
    if sha256(MAIN_CONFIG.read_bytes()) != a["worker_config_sha256"] or cfg.claude_model != a["model"]:
        raise ValueError("private worker configuration changed")
    if a["mode"] == "fake":
        cfg = replace(cfg, claude_backend="fake")
    elif a["mode"] != "claude" or cfg.claude_backend != "claude":
        raise ValueError("unexpected backend")
    if cfg.isolation != "linux-container" or cfg.limits.timeout_s > 300 or cfg.oauth is not None:
        raise ValueError("private worker configuration is not isolated")
    svc = TaskService(cfg)
    try:
        caller = "operator-handoff"
        if action == "child-check":
            from .workers.container import helper_check
            checks = helper_check(cfg, "claude")
            ok = checks and all(v["ok"] for v in checks.values())
            detail = checks.get("container_claude_auth", {}).get("detail", "")
            print(json.dumps({"subscription_login": bool(ok and "claude.ai" in detail)}))
        elif action == "child-prepare":
            t = a["task"]
            tid = svc.submit_task(relay_opt_in=True, role_id=t["role_id"], worker="claude", objective=t["objective"],
                                  context_ids=t["context_ids"], output_contract=t["output_contract"],
                                  idempotency_key="handoff-" + t["id"], caller=caller)["task_id"]
            m = svc.inspect_context(tid, caller)
            if not m["ready"] or not m["manifest"]["package"]["synthetic"]:
                raise ValueError("private worker context is blocked or not synthetic")
            print(json.dumps({"task_id": tid, "manifest_hash": m["manifest_hash"],
                              "prompt_sha256": m["manifest"]["prompt_sha256"], "model": cfg.claude_model,
                              "manifest": m["manifest"]}))
        else:
            p = a["private"]
            s = svc._snapshot(svc._task(p["task_id"], caller))
            if s.manifest_hash != p["manifest_hash"] or s.manifest["prompt_sha256"] != a["prompt_sha256"]:
                raise ValueError("private task no longer matches review")
            job = await svc.start_job(p["task_id"], p["manifest_hash"], caller)
            await svc.wait(job["job_id"], caller, timeout=310)
            j = svc.store.get_job(job["job_id"])
            r = j["result"] or {}
            result = {"state": j["state"], "usage": j["usage"] or "unknown", "model": r.get("model"),
                      "private_task_id": p["task_id"], "private_job_id": j["id"]}
            if j["state"] == "succeeded":
                result["strategy"] = json.loads((svc.workspace(p["task_id"]) / "out/strategy.json").read_text())
            out = canonical(result)
            if len(out) > handoff.MAX_PACKET:
                raise ValueError("worker result exceeds its bound")
            print(out.decode())
    finally:
        await svc.aclose()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["prepare", "run", "child-check", "child-prepare", "child-run"])
    ap.add_argument("--task-id")
    ap.add_argument("--caller")
    ap.add_argument("--manifest-hash")
    ap.add_argument("--mode", choices=["fake", "claude"], default="fake")
    ap.add_argument("--approval-sha")
    ap.add_argument("--approve-one-real-run", action="store_true")
    ap.add_argument("--request", type=Path)
    a = ap.parse_args()
    if a.action.startswith("child-"):
        if os.geteuid() != pwd.getpwnam("relay").pw_uid or not a.request:
            raise ValueError("child runs only as the private relay account")
        asyncio.run(child(a.action, a.request))
        return
    if os.geteuid() != 0 or os.environ.get("SUDO_USER"):
        raise ValueError("operator commands require root's own SSH session, never the MCP sudo route")
    import re
    if not a.task_id or not re.fullmatch(r"task_[0-9a-f]{20}", a.task_id):
        raise ValueError("valid task id required")
    cfg = load_config(IT_CONFIG)
    if a.action == "prepare":
        prepare(cfg, a.task_id, a.caller, a.manifest_hash, a.mode)
    else:
        run(cfg, a.task_id, a.approval_sha, a.approve_one_real_run)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print("Handoff refused:", str(e), file=sys.stderr)
        sys.exit(1)
