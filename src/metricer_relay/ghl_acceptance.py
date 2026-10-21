"""GHL acceptance: the separate browser validation of the assembled GHL page for a Gusten build.

The build worker never sets it. Its draft always says ghl_acceptance="unverified" (the contract allows
nothing else), and its local_preview_qa covers only what the local preview shows. After the page is
assembled in GHL with native elements, a separate browser step checks every button and CTA there and
the operator records that report:
  python -m metricer_relay --config relay.toml ghl-acceptance record <job_id> <report.json>
The report is kept in <data_dir>/ghl-acceptance/<job_id>.json, outside every task folder, so no worker
can reach it. It counts only while it names the job's current validated draft hash and covers every
button and CTA label of that draft. There is no MCP tool for it.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from pydantic import ValidationError

from .config import RelayConfig
from .content import GHL_UNVERIFIED, GUSTEN_CONTRACT, GhlAcceptanceReport, GustenBuild, _safe_errors, ghl_acceptance_status
from .snapshot import canonical
from .store import Store

ACCEPTANCE_DIR = "ghl-acceptance"
MAX_REPORT = 64_000
JOB_RE = re.compile(r"job_[0-9a-f]{20}")


def _path(cfg: RelayConfig, job_id: str) -> Path:
    if not JOB_RE.fullmatch(job_id):
        raise ValueError("invalid job id")
    return cfg.data_dir / ACCEPTANCE_DIR / f"{job_id}.json"


def _read(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path.name} is too big")
    return raw


def pinned_draft(cfg: RelayConfig, store: Store, job: dict) -> tuple[GustenBuild, str]:
    """The validated draft of a succeeded Gusten job, only while it matches the recorded hash."""
    task = store.get_task(job["task_id"])
    if task is None or task["output_contract"] != GUSTEN_CONTRACT or job["state"] != "succeeded":
        raise ValueError("only a succeeded Gusten build job can be accepted")
    want = (job["result"] or {}).get("full_draft_sha256")
    try:
        raw = _read(cfg.data_dir / "tasks" / job["task_id"] / "out" / "strategy.json", 4 * cfg.limits.max_output_bytes)
    except OSError:
        raise ValueError("the validated draft is no longer available") from None
    if not want or hashlib.sha256(raw).hexdigest() != want:
        raise ValueError("the stored draft no longer matches the validated draft")
    return GustenBuild.model_validate_json(raw), want


def check(cfg: RelayConfig, store: Store, job_id: str, raw: bytes) -> tuple[GhlAcceptanceReport, str]:
    """(report, 'verified' | 'rejected') for this job's current validated draft, or ValueError."""
    job = store.get_job(job_id) if JOB_RE.fullmatch(job_id) else None
    if job is None:
        raise ValueError("unknown job id")
    if len(raw) > MAX_REPORT:
        raise ValueError("acceptance report is too big")
    try:
        report = GhlAcceptanceReport.model_validate_json(raw)
    except ValidationError as e:
        raise ValueError(f"acceptance report is invalid: {_safe_errors(e)}"[:400]) from None
    if report.job_id != job_id:
        raise ValueError("the acceptance report names another job")
    draft, sha = pinned_draft(cfg, store, job)
    if report.draft_sha256 != sha:
        raise ValueError("the acceptance report was made for another version of the draft")
    return report, ghl_acceptance_status(report, draft)


def record(cfg: RelayConfig, job_id: str, raw: bytes) -> dict:
    """Operator step: validate a browser report and store it for get_result. Replaces an earlier report."""
    report, status = check(cfg, Store(cfg.db_path), job_id, raw)
    path = _path(cfg, job_id)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_name(f".{job_id}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(canonical(report.model_dump()))
    os.replace(tmp, path)
    return {"job_id": job_id, "ghl_acceptance": status, "draft_sha256": report.draft_sha256}


def read(cfg: RelayConfig, store: Store, job: dict) -> dict:
    """get_result's ghl_acceptance block. Anything short of a valid, current report is 'unverified'."""
    unverified = {"status": GHL_UNVERIFIED,
                  "note": "native GHL editability is checked only by a separate browser validation of the GHL page, never by the build worker"}
    try:
        raw = _read(_path(cfg, job["id"]), MAX_REPORT)
    except FileNotFoundError:
        return unverified
    except (OSError, ValueError):
        return {**unverified, "problem": "the recorded acceptance report could not be read"}
    try:
        report, status = check(cfg, store, job["id"], raw)
    except ValueError as e:
        return {**unverified, "problem": f"recorded acceptance report not used: {e}"[:300]}
    return {"status": status, "validator": report.validator, "ghl_page_url": report.ghl_page_url,
            "checked_at": report.checked_at, "draft_sha256": report.draft_sha256,
            "buttons": [b.model_dump() for b in report.buttons]}


def record_file(cfg: RelayConfig, job_id: str, report_path: Path) -> dict:
    return record(cfg, job_id, _read(report_path, MAX_REPORT))
