"""Bounded real-text route for the content roles (JP, GaryVee, Jame Preneur).

The public OAuth endpoint stays credential-free and fake-only. For a content task whose context IDs
are exactly the reviewed set in the root-owned policy, it records the task, shows a manifest built
from the policy, and on start drops one request into a mailbox. A separate private dispatcher
(content_dispatcher.py, the worker account) checks the request against the same policy, its
allowance and provider-only egress, runs the existing bounded Codex pipeline once, and posts the
validated draft back. The endpoint validates the draft again and checks its hash before storing it.

Policy file (root-owned, not writable by others), e.g. /etc/metricer-relay/content-dispatch.json:
  {"version": 1, "caller": "oauth:<Tim's client id>", "codex_model": "<model>",
   "expires_at": <unix time>, "max_runs_total": 6, "max_runs_per_day": 3,
   "endpoint_uid": <relay-it uid>, "dispatcher_uid": <relay uid>,
   "package": {"id": "...", "version": "...", "status": "approved"},
   "roles": {"jp": {"context": [{"id": "...", "type": "instruction", "sha256": "<64 hex>", "chars": 1234}, ...]}, ...}}

Production policies use version 2 and may set expires_at/max_runs_total/max_runs_per_day
to null to remove Relay's temporary usage gates. All other policy checks still apply.

Gusten (funnel build) takes the same route on the Claude worker: the policy then also pins
"claude_model" and lists a "gusten" role with at least one reference (the approved structure or copy).
Its build files and screenshots travel separately from the JSON packet: the dispatcher copies each
listed, hash-checked file to outbox/<task_id>.files/<sha256> before it posts the result, and the
endpoint copies them into its own task folder only if every one matches the validated draft, so
get_build_file serves them like a local build. Real Gusten runs stay blocked at inspection.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .config import RelayConfig
from .content import BUILD_ROLE_CONTRACTS, MAX_BUILD_FILE_BYTES, ROLE_CONTRACTS, BuildFileError
from .snapshot import canonical, sha256

OWNER_UID = 0  # the policy's owner (tests substitute their own uid)
MAX_POLICY = 64_000
MAX_PACKET = 128_000
MAX_DELIVERY_BYTES = 25_000_000  # all build files and screenshots of one Gusten job
ROUTE_CONTRACTS = {**ROLE_CONTRACTS, **BUILD_ROLE_CONTRACTS}
ROUTE_WORKERS = {"gusten": "claude"}  # every other routed role runs on Codex
TASK_RE = re.compile(r"task_[0-9a-f]{20}")
HEX64 = re.compile(r"[0-9a-f]{64}")
CALLER_RE = re.compile(r"oauth:[A-Za-z0-9._-]{8,128}")
MODEL_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
CONTEXT_TYPES = ("instruction", "skill", "business_fact", "personal_fact", "reference")  # registry types except draft
DISPATCH_CALLER_PREFIX = "dispatch:"


@dataclass(frozen=True)
class Policy:
    raw: dict
    sha256: str

    @property
    def caller(self) -> str:
        return self.raw["caller"]

    @property
    def model(self) -> str:
        return self.raw["codex_model"]

    def model_for(self, role: str) -> str | None:
        return self.raw.get("claude_model") if route_worker(role) == "claude" else self.raw["codex_model"]

    def contexts(self, role: str) -> list[dict]:
        return self.raw["roles"].get(role, {}).get("context", [])

    def context_ids(self, role: str) -> list[str]:
        return [c["id"] for c in self.contexts(role)]


def route_worker(role: str) -> str:
    return ROUTE_WORKERS.get(role, "codex")


def _owned_file(path: Path, owner: int, max_bytes: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != owner or s.st_mode & 0o022 or s.st_size > max_bytes:
            raise ValueError(f"{path.name} must be a regular file owned by uid {owner}, not writable by others, at most {max_bytes} bytes")
        raw = os.read(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError(f"{path.name} is too big")
    return raw


def _trusted_dirs(d: Path, owner: int) -> None:
    """d is owned by `owner` and every ancestor by root or `owner`, none writable by others
    (a root-owned sticky parent such as /tmp is tolerated, as in handoff.read_packet)."""
    s = d.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != owner or s.st_mode & 0o022:
        raise ValueError(f"{d} must be a folder owned by uid {owner} and not writable by others")
    for p in d.parents:
        st = p.lstat()
        sticky_root = st.st_uid == 0 and bool(st.st_mode & stat.S_ISVTX)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, owner, OWNER_UID) or (st.st_mode & 0o022 and not sticky_root):
            raise ValueError("unsafe mailbox ancestor")


def load_policy(path: Path, now: float | None = None) -> Policy:
    _trusted_dirs(path.parent, OWNER_UID)
    raw = _owned_file(path, OWNER_UID, MAX_POLICY)
    p = json.loads(raw)
    if not isinstance(p, dict) or type(p.get("version")) is not int or p["version"] not in (1, 2):
        raise ValueError("content dispatch policy must be a version 1 or 2 object")
    required = {"version", "caller", "codex_model", "expires_at", "max_runs_total", "max_runs_per_day",
                "endpoint_uid", "dispatcher_uid", "package", "roles"}
    if not required <= set(p) <= required | {"claude_model"}:
        raise ValueError("content dispatch policy has missing or unknown keys")
    if not isinstance(p["caller"], str) or not CALLER_RE.fullmatch(p["caller"]):
        raise ValueError("policy caller must be one OAuth client (oauth:<client_id>)")
    if not isinstance(p["codex_model"], str) or not MODEL_RE.fullmatch(p["codex_model"]):
        raise ValueError("policy codex_model must be a pinned model name")
    claude_roles = isinstance(p["roles"], dict) and any(route_worker(r) == "claude" for r in p["roles"])
    if ("claude_model" in p or claude_roles) and (not isinstance(p.get("claude_model"), str) or not MODEL_RE.fullmatch(p["claude_model"])):
        raise ValueError("policy claude_model must be a pinned model name (required for gusten)")
    for k in ("endpoint_uid", "dispatcher_uid"):
        if isinstance(p[k], bool) or not isinstance(p[k], (int, float)) or p[k] < 0:
            raise ValueError(f"policy {k} must be a non-negative number")
    from .usage_policy import validate_usage
    validate_usage(p, legacy_ceiling=50, now=now)
    if p["endpoint_uid"] == p["dispatcher_uid"] or 0 in (p["endpoint_uid"], p["dispatcher_uid"]):
        raise ValueError("endpoint and dispatcher must be different non-root accounts")
    pkg = p["package"]
    if (not isinstance(pkg, dict) or set(pkg) != {"id", "version", "status"} or pkg["status"] != "approved"
            or not all(isinstance(v, str) and v for v in pkg.values())):
        raise ValueError("policy package must name an approved package (id, version, status)")
    roles = p["roles"]
    if not isinstance(roles, dict) or not roles or not set(roles) <= set(ROUTE_CONTRACTS):
        raise ValueError("policy roles must be content roles: " + ", ".join(ROUTE_CONTRACTS))
    for role, r in roles.items():
        ctx = r.get("context") if isinstance(r, dict) and set(r) == {"context"} else None
        if not isinstance(ctx, list) or not 1 <= len(ctx) <= 20:
            raise ValueError(f"policy role {role} needs 1-20 context entries")
        ids = [c.get("id") for c in ctx if isinstance(c, dict)]
        if len(ids) != len(ctx) or len(set(ids)) != len(ids):
            raise ValueError(f"policy role {role} has malformed or repeated context ids")
        for c in ctx:
            if (set(c) != {"id", "type", "sha256", "chars"} or not isinstance(c["id"], str) or not c["id"]
                    or c["type"] not in CONTEXT_TYPES or not isinstance(c["sha256"], str) or not HEX64.fullmatch(c["sha256"])
                    or isinstance(c["chars"], bool) or not isinstance(c["chars"], int) or c["chars"] <= 0):
                raise ValueError(f"policy role {role}: each context needs id, type, sha256 (64 hex) and chars")
        if role != "jame-preneur" and any(c["type"] == "personal_fact" for c in ctx):
            raise ValueError("personal facts are restricted to jame-preneur")
        if not any(c["type"] in ("instruction", "skill") for c in ctx):
            raise ValueError(f"policy role {role} has no instruction")
        if role in BUILD_ROLE_CONTRACTS and not any(c["type"] == "reference" for c in ctx):
            raise ValueError(f"policy role {role} needs a reference (the approved structure or copy it builds)")
        if sum(c["chars"] for c in ctx) > 16_000:
            raise ValueError(f"policy role {role} exceeds the 16,000-character context limit")
    return Policy(raw=p, sha256=sha256(raw))


# --- endpoint side ---------------------------------------------------------------------------

def configured(cfg: RelayConfig) -> bool:
    return cfg.content_dispatch_dir is not None and cfg.content_policy is not None and cfg.worker == "fake"


def match(cfg: RelayConfig, task: dict) -> Policy | None:
    """The policy if this endpoint task takes the dispatcher route, else None. Raises ValueError when
    the route is configured but its policy cannot be trusted (never falls back silently)."""
    if not configured(cfg) or task["role_id"] not in ROUTE_CONTRACTS or task["worker"] != route_worker(task["role_id"]):
        return None
    pol = load_policy(cfg.content_policy)
    return pol if list(task["context_ids"]) == pol.context_ids(task["role_id"]) else None


def task_problems(pol: Policy, task: dict) -> list[str]:
    problems = []
    if task["caller"] != pol.caller:
        problems.append("this route is pinned to another OAuth client")
    if task["output_contract"] != ROUTE_CONTRACTS.get(task["role_id"]):
        problems.append("output_contract does not match the role")
    if list(task["context_ids"]) != pol.context_ids(task["role_id"]):
        problems.append("context ids differ from the reviewed set")
    return problems


def manifest(cfg: RelayConfig, pol: Policy, task: dict) -> dict:
    from . import content, snapshot
    from .output import schema_bytes
    ctx = pol.contexts(task["role_id"])
    code = sha256(b"".join(Path(m.__file__).read_bytes() for m in (snapshot, content)))
    problems = task_problems(pol, task)
    worker = route_worker(task["role_id"])
    extra = {"delivery": "build files and screenshots are copied from the dispatcher only if each matches "
                         "the validated draft's sha256; get_build_file serves them"} if task["role_id"] in BUILD_ROLE_CONTRACTS else {}
    return {
        "task_id": task["id"], "role_id": task["role_id"], "worker": worker, **extra,
        "worker_backend": f"{worker}:private-dispatcher (model {pol.model_for(task['role_id'])}; endpoint launches no worker)",
        "caller": task["caller"], "objective": task["objective"], "objective_label": "proposed brief",
        "output_contract": task["output_contract"],
        "output_schema_sha256": sha256(schema_bytes(task["output_contract"])),
        "package": pol.raw["package"],
        "contexts": [{**c, "approval": "approved", "placement": "instruction" if c["type"] in ("instruction", "skill") else "data"}
                     for c in ctx],
        "context_chars": sum(c["chars"] for c in ctx),
        "limits": cfg.limits.as_dict(),
        "prompt_sha256": None,
        "prompt_note": "built privately from exactly these hashed files, this objective and prompt code "
                       f"{code[:16]}; the dispatcher refuses if any file differs",
        "prompt_code_sha256": code,
        "policy_sha256": pol.sha256,
        "isolation": {"mechanism": "private dispatcher on the worker account; endpoint has no credentials",
                      "network": "provider-only egress in enforce mode is required before the job runs"},
        "authorization": {"runs_total": pol.raw["max_runs_total"], "runs_per_day": pol.raw["max_runs_per_day"],
                          "expires_at": pol.raw["expires_at"], "retries": 0, "timeout_s": 300},
        "missing_inputs": [], "problems": problems, "blocked": bool(problems),
    }


def request_packet(task: dict, manifest_hash: str, job_id: str, pol: Policy) -> dict:
    return {"task_id": task["id"], "job_id": job_id, "caller": task["caller"], "role_id": task["role_id"],
            "objective": task["objective"], "context_ids": list(task["context_ids"]),
            "output_contract": task["output_contract"], "manifest_hash": manifest_hash,
            "policy_sha256": pol.sha256, "created_at": time.time()}


def write_new(path: Path, value: dict | bytes, max_bytes: int = MAX_PACKET) -> None:
    data = value if isinstance(value, bytes) else canonical(value)
    if len(data) > max_bytes:
        raise ValueError("packet too big")
    # Publish only complete bytes. Readers never see an empty/partial result packet.
    import uuid
    temp = path.parent / (".packet-" + uuid.uuid4().hex)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        os.fchmod(fd, 0o640)  # shared setgid mailbox group, independent of service umask
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp, path, follow_symlinks=False)  # atomic, refuses every existing destination
    finally:
        temp.unlink(missing_ok=True)


def _listed_files(draft) -> list[tuple[str, str]]:
    """(path, sha256) of every file a validated Gusten draft lists: build files, then screenshots."""
    return [(f.path, f.sha256) for f in draft.build_files] + [(s.path, s.sha256) for s in draft.preview.screenshots]


def build_files_dir(cfg: RelayConfig, task_id: str) -> Path:
    if not TASK_RE.fullmatch(task_id):
        raise ValueError("invalid task id")
    return cfg.content_dispatch_dir / "outbox" / f"{task_id}.files"


def export_build_files(cfg: RelayConfig, task_id: str, ws: Path, draft) -> int:
    """Dispatcher side, before the result packet: copy each listed file of the validated draft from the
    job folder to outbox/<task_id>.files/<sha256>, re-checking every hash. Returns the bytes copied."""
    from .content import read_build_file
    dest = build_files_dir(cfg, task_id)
    dest.mkdir(mode=0o750)  # new for this request; refuses an existing folder
    os.chmod(dest, 0o750)
    total = 0
    for path, digest in _listed_files(draft):
        raw = read_build_file(ws, path)
        if sha256(raw) != digest:
            raise BuildFileError(f"build file {path} changed before delivery")
        total += len(raw)
        if total > MAX_DELIVERY_BYTES:
            raise BuildFileError(f"build files exceed {MAX_DELIVERY_BYTES} bytes")
        try:
            write_new(dest / digest, raw, MAX_BUILD_FILE_BYTES)
        except FileExistsError:  # two listed files with the same bytes
            pass
    return total


def import_build_files(cfg: RelayConfig, pol: Policy, task: dict, ws: Path, draft) -> None:
    """Endpoint side: copy the dispatcher's files into this task folder at their listed paths, only when
    each is the dispatcher's own regular file with the listed sha256, then verify them as a local build."""
    from .content import verify_build_files
    files = _listed_files(draft)
    if not files:
        return
    owner = pol.raw["dispatcher_uid"]
    src = build_files_dir(cfg, task["id"])
    _trusted_dirs(src, owner)
    total = 0
    for path, digest in files:
        try:
            raw = _owned_file(src / digest, owner, MAX_BUILD_FILE_BYTES)
        except FileNotFoundError:
            raise BuildFileError(f"the dispatcher did not deliver {path}") from None
        total += len(raw)
        if total > MAX_DELIVERY_BYTES or sha256(raw) != digest:
            raise BuildFileError(f"the delivered {path} differs from the validated draft")
        target = ws / path  # the contract already confined it to plain names under out/build/ or out/preview/
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
    verify_build_files(ws, draft)


def submit_request(cfg: RelayConfig, task: dict, manifest_hash: str, job_id: str) -> dict:
    pol = load_policy(cfg.content_policy)
    req = request_packet(task, manifest_hash, job_id, pol)
    inbox = cfg.content_dispatch_dir / "inbox"
    _trusted_dirs(inbox, pol.raw["endpoint_uid"])
    write_new(inbox / f"{task['id']}.json", req)
    return req


def read_packet(d: Path, name: str, owner: int) -> dict:
    if not re.fullmatch(r"task_[0-9a-f]{20}\.(json|cancel)", name):
        raise ValueError("invalid packet name")
    _trusted_dirs(d, owner)
    data = json.loads(_owned_file(d / name, owner, MAX_PACKET) or b"{}")
    if not isinstance(data, dict):
        raise ValueError("invalid packet")
    return data


async def receive(svc, job_id: str, task: dict, snapshot, ws: Path, cancel: asyncio.Event) -> None:
    """Wait for the dispatcher's result for this exact request; never start a worker here."""
    from .output import ContractViolation, validate_output
    from .service import _summary
    cfg = svc.cfg
    start = time.monotonic()
    svc.store.update_job(job_id, state="running", started_at=time.time())
    try:
        pol = load_policy(cfg.content_policy)
        req_raw = _owned_file(cfg.content_dispatch_dir / "inbox" / f"{task['id']}.json", pol.raw["endpoint_uid"], MAX_PACKET)
        req_sha = sha256(req_raw)
        outbox = cfg.content_dispatch_dir / "outbox"
        # The dispatcher's own run is capped at 300 s; allow it a short queue and readiness check.
        while time.monotonic() - start < cfg.limits.timeout_s + 600:
            if cancel.is_set():
                try:
                    write_new(cfg.content_dispatch_dir / "inbox" / f"{task['id']}.cancel", b"{}")
                except FileExistsError:
                    pass
                svc.store.finish_job(job_id, "cancelled", error="cancelled; the dispatcher stops its worker and does not retry")
                return
            try:
                r = read_packet(outbox, f"{task['id']}.json", pol.raw["dispatcher_uid"])
            except FileNotFoundError:
                await asyncio.sleep(0.2)
                continue
            if r.get("request_sha256") != req_sha:
                raise ValueError("dispatcher result belongs to another request")
            if r.get("state") != "succeeded":
                svc.store.finish_job(job_id, "failed", error=("dispatcher: " + str(r.get("error") or r.get("state")))[:500],
                                     usage=r.get("usage", "unknown"))
                return
            if r.get("model") not in (None, pol.model_for(task["role_id"])):
                raise ValueError("worker reported an unexpected model")
            allowed = [c["id"] for c in pol.contexts(task["role_id"])]
            try:
                out = validate_output(json.dumps(r["draft"]).encode(), allowed, cfg.limits.max_output_bytes, task["output_contract"])
            except ContractViolation as e:
                svc.store.finish_job(job_id, "output_invalid", error=str(e)[:500])
                return
            draft = out.model_dump_json(indent=2).encode("utf-8")
            digest = hashlib.sha256(draft).hexdigest()
            if digest != r.get("draft_sha256"):
                raise ValueError("draft hash differs from the dispatcher's validated draft")
            if task["role_id"] in BUILD_ROLE_CONTRACTS:
                try:
                    import_build_files(cfg, pol, task, ws, out)
                except BuildFileError as e:
                    svc.store.finish_job(job_id, "output_invalid", error=str(e)[:500])
                    return
                except (OSError, ValueError) as e:
                    svc.store.finish_job(job_id, "output_invalid", error=f"build files could not be delivered ({type(e).__name__})")
                    return
            (ws / "out" / "strategy.json").write_bytes(draft)
            svc.store.finish_job(job_id, "succeeded", exit_code=0, usage=r.get("usage", "unknown"),
                                 result={"summary": _summary(out, cfg.limits.max_summary_chars), "model": r.get("model"),
                                         "artifacts": svc._artifacts(ws), "full_draft_sha256": digest,
                                         "full_draft_chars": len(draft.decode("utf-8")),
                                         "notes": ["Private dispatcher run on the dedicated subscription login; "
                                                   "draft validated twice and hash-checked"]})
            return
        svc.store.finish_job(job_id, "timed_out", error="no dispatcher result within the time limit; not retried")
    except (OSError, ValueError, KeyError, TypeError) as e:
        svc.store.finish_job(job_id, "failed", error=f"invalid or unavailable dispatcher result ({type(e).__name__})")
    finally:
        svc._cancel.pop(job_id, None)


# --- private side: the snapshot gate ----------------------------------------------------------

def real_content_problems(cfg: RelayConfig, task: dict, loaded: list, pkg: dict) -> list[str]:
    """Why a real (non-fake) content worker may not run in this process; [] means allowed.
    Allowed only in the private dispatcher's configuration, for a dispatcher-owned task, with the
    exact reviewed files, the pinned model and provider-only egress enforced by the helper."""
    if cfg.content_policy is None or cfg.content_dispatch_dir is None or cfg.worker != "codex":
        return ["real content workers run only through the private content dispatcher, with provider-only egress enforced"]
    if cfg.oauth is not None or cfg.isolation != "linux-container" or cfg.limits.timeout_s > 300:
        return ["the content dispatcher must be a private Linux-container configuration with a 300 s cap"]
    try:
        pol = load_policy(cfg.content_policy)
    except (OSError, ValueError) as e:
        return [f"content dispatch policy unavailable: {e}"]
    problems = []
    if not task["caller"].startswith(DISPATCH_CALLER_PREFIX):
        problems.append("only dispatcher-owned tasks may run real content workers")
    if (pkg.get("synthetic") is not False or
            {k: pkg.get(k) for k in ("id", "version", "status")} != pol.raw["package"]):
        problems.append("the context package differs from the reviewed policy")
    if route_worker(task["role_id"]) == "claude":
        if cfg.claude_backend != "claude" or not cfg.claude_model or cfg.claude_model != pol.model_for(task["role_id"]):
            problems.append("the configured Claude model differs from the policy")
    elif cfg.codex_model != pol.model:
        problems.append("the configured Codex model differs from the policy")
    want = {c["id"]: c for c in pol.contexts(task["role_id"])}
    if list(task["context_ids"]) != list(want):
        problems.append("context ids differ from the reviewed set")
    for c in loaded:
        w = want.get(c.entry.id)
        if w is None or w["sha256"] != c.entry.sha256 or w["type"] != c.entry.type or w["chars"] != len(c.text):
            problems.append(f"context {c.entry.id!r} differs from the reviewed policy")
    if egress_mode(cfg) != "enforce":
        problems.append("provider-only egress is not in enforce mode (worker.conf EGRESS_MODE)")
    return problems


def egress_mode(cfg: RelayConfig) -> str:
    try:
        for line in cfg.container_helper_conf.read_text().splitlines():
            if line.startswith("EGRESS_MODE="):
                return line.split("=", 1)[1].strip()
    except OSError:
        return "unknown"
    return "off"
