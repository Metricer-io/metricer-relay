"""TaskService: submit -> inspect -> start -> status/result/cancel.

No step triggers the next one. A task gets at most one job; nothing is retried.
Every operation names its caller, and a task or job is visible only to the caller
that submitted the task; others get the same answer as for an unknown id.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from . import snapshot as snap_mod
from . import dispatch, handoff
from .config import RelayConfig
from .output import CONTRACT_ID, ContractViolation, validate_output
from .content import (BUILD_ROLE_CONTRACTS, GUSTEN_CONTRACT, IMAGE_SUFFIXES, ROLE_CONTRACTS, BuildFileError,
                      GustenBuild, check_out_tree, read_build_file, seal_build, verify_build_files)
from .registry import ContextRejected, RegistryError, load_registry
from .store import ACTIVE_STATES, SlotBusy, Store, StoreError, group_alive
from .workers import container as container_mod
from .workers import event_parser, preview_command, sandboxed_command, worker_workdir
from .workers.process import run_process

IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
NOT_FOUND_TASK = "unknown task_id for this caller (tasks are visible only to their owner)"
NOT_FOUND_JOB = "unknown job_id for this caller (jobs are visible only to their owner)"
# get_full_draft returns the validated draft in pages of this many characters, so each response stays bounded.
FULL_DRAFT_PAGE_CHARS = 12_000
# relay-build-preview: two browser runs of at most 60 s each, plus copying and the image start.
PREVIEW_TIMEOUT_S = 180.0


class RelayError(ValueError):
    """Expected, caller-facing failure. The message is safe to return."""


class TaskService:
    def __init__(self, cfg: RelayConfig):
        self.cfg = cfg
        cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # One relay process per data directory, so restart recovery cannot mark
        # another live process's job as interrupted.
        self._lock_fd = os.open(cfg.data_dir / "relay.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._lock_fd)
            raise RelayError("another relay process is using this data directory") from None
        self.store = Store(cfg.db_path)
        self.interrupted_on_start = self.store.mark_interrupted()
        self._cancel: dict[str, asyncio.Event] = {}
        self._runs: dict[str, asyncio.Task] = {}
        self._start_lock = asyncio.Lock()

    # --- paths -------------------------------------------------------------
    def workspace(self, task_id: str) -> Path:
        return self.cfg.data_dir / "tasks" / task_id

    def _rel(self, p: Path) -> str:
        return str(p.relative_to(self.cfg.data_dir))

    # --- submit ------------------------------------------------------------
    def submit_task(self, *, relay_opt_in: bool, role_id: str, worker: str, objective: str,
                    context_ids: list[str], output_contract: str, idempotency_key: str, caller: str) -> dict:
        if relay_opt_in is not True:
            raise RelayError("relay_opt_in must be true: Relay runs only for tasks explicitly opted in")
        expected_contract = {"russell": CONTRACT_ID, **ROLE_CONTRACTS, **BUILD_ROLE_CONTRACTS}.get(role_id)
        if expected_contract is None:
            raise RelayError("unsupported role_id")
        if role_id in BUILD_ROLE_CONTRACTS and worker != "claude":
            raise RelayError("gusten requires worker='claude'")
        if role_id in ROLE_CONTRACTS and worker != "codex":
            raise RelayError("content roles currently require worker='codex'; Claude stays limited to Russell and Gusten")
        if worker not in ("codex", "claude"):
            raise RelayError("worker must be 'codex' or 'claude'")
        if output_contract != expected_contract:
            raise RelayError(f"output_contract must be {expected_contract!r} for this role")
        objective = objective.strip()
        if not objective or len(objective) > self.cfg.limits.max_objective_chars:
            raise RelayError(f"objective must be 1-{self.cfg.limits.max_objective_chars} characters")
        if not IDEMPOTENCY_RE.match(idempotency_key):
            raise RelayError("idempotency_key must be 8-128 characters of letters, digits, '.', '_', ':' or '-'")
        if not context_ids or len(context_ids) > 20 or len(set(context_ids)) != len(context_ids):
            raise RelayError("context_ids must be 1-20 distinct ids")
        fields = {"role_id": role_id, "worker": worker, "objective": objective,
                  "context_ids": list(context_ids), "output_contract": output_contract, "caller": caller}
        try:
            pol = dispatch.match(self.cfg, fields)
        except (OSError, ValueError) as e:
            raise RelayError(f"content dispatch policy unavailable: {e}"[:500]) from None
        # A dispatcher-routed task runs on the private side; this relay needs no worker of its own.
        if pol is None and worker == "claude" and self.cfg.claude_backend == "off" and self.cfg.claude_handoff_dir is None:
            raise RelayError("the claude worker is not enabled in this relay's config ([claude] backend)")
        if pol is not None:  # reviewed real files live only on the private side; the policy names them
            problems = dispatch.task_problems(pol, fields)
            if problems:
                raise RelayError("; ".join(problems))
        else:
            try:
                reg = load_registry(self.cfg.context_root)
                for cid in context_ids:
                    reg.get(cid, role_id)
            except (RegistryError, ContextRejected) as e:
                raise RelayError(str(e)) from None
        if handoff.is_handoff(self.cfg, fields):
            try:
                handoff.validate_task(fields)
            except ValueError as e:
                raise RelayError(str(e)) from None
        req_hash = snap_mod.sha256(snap_mod.canonical({k: v for k, v in fields.items() if k != "caller"}))
        try:
            task, created = self.store.create_task(idempotency_key=idempotency_key, request_hash=req_hash, fields=fields)
        except StoreError as e:
            raise RelayError(str(e)) from None
        return {"task_id": task["id"], "created": created, "state": self._task_state(task["id"]),
                "next_step": "call inspect_context to review the exact manifest before any run"}

    def _task(self, task_id: str, caller: str) -> dict:
        t = self.store.get_task(task_id) if isinstance(task_id, str) else None
        if t is None or not isinstance(caller, str) or t["caller"] != caller:
            raise RelayError(NOT_FOUND_TASK)
        return t

    def _task_state(self, task_id: str) -> str:
        job = self.store.get_job_for_task(task_id)
        return job["state"] if job else "prepared"

    # --- inspect -----------------------------------------------------------
    def _snapshot(self, task: dict) -> snap_mod.Snapshot:
        try:
            pol = dispatch.match(self.cfg, task)
        except (OSError, ValueError) as e:
            raise RelayError(f"content dispatch policy unavailable: {e}"[:500]) from None
        if pol is not None:
            m = dispatch.manifest(self.cfg, pol, task)
            return snap_mod.Snapshot(manifest=m, manifest_hash=snap_mod.sha256(snap_mod.canonical(m)), prompt="",
                                     blocked=m["blocked"], profile=json.dumps({"dispatch_policy_sha256": pol.sha256}))
        if handoff.is_handoff(self.cfg, task):
            profile = handoff.policy(self.cfg)
            s = snap_mod.build_snapshot(self.cfg, task, ["operator-mediated-claude"], profile)
            s.manifest["worker_backend"] = "claude:operator-once (root approval required; no endpoint worker)"
            s.manifest["claude_model"] = self.cfg.claude_model
            s.manifest["caller"] = task["caller"]
            s.manifest["isolation"]["mechanism"] = "operator-mediated; endpoint has no real-worker access"
            s.manifest["isolation"]["network"] = "endpoint fake containers offline; authorized operator uses separate existing Claude worker network"
            s.manifest_hash = snap_mod.sha256(snap_mod.canonical(s.manifest))
            return s
        argv, _, profile = sandboxed_command(self.cfg, self.workspace(task["id"]), task["worker"], task["output_contract"])
        return snap_mod.build_snapshot(self.cfg, task, argv, profile)

    def inspect_context(self, task_id: str, caller: str) -> dict:
        task = self._task(task_id, caller)
        s = self._snapshot(task)
        self.store.save_manifest(task_id, s.manifest_hash, s.manifest, s.blocked)
        return {"manifest_hash": s.manifest_hash, "ready": not s.blocked, "manifest": s.manifest}

    # --- start -------------------------------------------------------------
    def live_orphans(self) -> list[dict]:
        """Workers recorded before a restart whose process group still exists. Dead ones are cleared.
        In linux-container mode any running worker container not owned by this process also counts."""
        live = []
        if self.cfg.isolation == "linux-container":
            running = container_mod.running_containers(self.cfg)
            if running is None:
                live.append({"job_id": "unknown", "pid": "container helper did not answer"})
            for tid in running or []:
                job = self.store.get_job_for_task(tid)
                if not (job and job["id"] in self._cancel):
                    live.append({"job_id": job["id"] if job else f"(no job for {tid})", "pid": f"container relay-{tid}"})
        for o in self.store.orphans():
            if o["pid"] and group_alive(o["pid"]):
                live.append(o)
            else:
                self.store.clear_orphan(o["job_id"])
        return live

    async def start_job(self, task_id: str, manifest_hash: str, caller: str) -> dict:
        task = self._task(task_id, caller)
        async with self._start_lock:
            orphans = self.live_orphans()
            if orphans:
                o = orphans[0]
                raise RelayError(f"a worker from before the last restart may still be running (job {o['job_id']}, "
                                 f"process group {o['pid']}); stop it, then start again")
            saved = self.store.get_manifest(manifest_hash) if isinstance(manifest_hash, str) else None
            if saved is None or saved["task_id"] != task_id:
                raise RelayError("manifest_hash was not produced by inspect_context for this task")
            s = self._snapshot(task)
            if s.manifest_hash != manifest_hash:
                raise RelayError("stale manifest: selected context or settings changed since inspection; inspect again")
            if s.blocked:
                raise RelayError("manifest is blocked: " + "; ".join(s.manifest["problems"])[:800])
            if handoff.is_handoff(self.cfg, task):
                try:
                    handoff.approval(self.cfg, task, manifest_hash)
                except (OSError, ValueError, KeyError):
                    raise RelayError("operator approval is missing, expired, consumed or does not match; nothing was launched") from None
            ws = self.workspace(task_id)
            routed = dispatch.match(self.cfg, task) is not None
            try:
                job = self.store.claim_job(task_id=task_id, manifest_hash=manifest_hash, caller=caller,
                                           workspace=self._rel(ws), max_active=self.cfg.limits.max_active_jobs)
            except SlotBusy as e:
                raise RelayError(str(e)) from None
            except StoreError as e:
                raise RelayError(str(e)) from None
            try:
                if ws.exists():
                    shutil.rmtree(ws)
                snap_mod.write_workspace(ws, s)
            except OSError:
                self.store.finish_job(job["id"], "failed", error="could not prepare the task workspace")
                raise RelayError("could not prepare the task workspace") from None
            if routed:
                try:
                    dispatch.submit_request(self.cfg, task, manifest_hash, job["id"])
                except (OSError, ValueError) as e:
                    self.store.finish_job(job["id"], "failed", error="could not hand the request to the dispatcher")
                    raise RelayError(f"could not hand the request to the dispatcher ({type(e).__name__}); nothing was launched") from None
            cancel = asyncio.Event()
            self._cancel[job["id"]] = cancel
            self._runs[job["id"]] = asyncio.create_task(self._run(job["id"], task, s, ws, cancel))
        return {"job_id": job["id"], "task_id": task_id, "state": "starting"}

    async def _run(self, job_id: str, task: dict, s: snap_mod.Snapshot, ws: Path, cancel: asyncio.Event) -> None:
        if handoff.is_handoff(self.cfg, task):
            await handoff.receive(self, job_id, task, s, ws, cancel)
            return
        if s.profile.startswith('{"dispatch_policy_sha256"'):
            await dispatch.receive(self, job_id, task, s, ws, cancel)
            return
        lim = self.cfg.limits
        argv, env, _ = sandboxed_command(self.cfg, ws, task["worker"], task["output_contract"])
        parser = event_parser(task["worker"], lim.max_event_line_bytes, task["output_contract"], worker_workdir(self.cfg, ws))
        events_path = ws / "out" / "events.jsonl"

        def started(pid: int) -> None:
            self.store.update_job(job_id, state="running", pid=pid, started_at=time.time())

        try:
            r = await run_process(argv, stdin=s.prompt.encode("utf-8"), cwd=ws, env=env, timeout_s=lim.timeout_s,
                                  max_stdout=lim.max_stdout_bytes, max_stderr=lim.max_stderr_bytes, cancel=cancel,
                                  grace_s=lim.cancel_grace_s, stdout_sink=events_path, on_stdout=parser.feed,
                                  on_started=started)
            (ws / "out" / "stderr_tail.txt").write_bytes(r.stderr_tail)
            parser.finish()  # parsed from the whole stream, not just the stored prefix
            oc = parser.outcome()
            usage = {"source": oc.usage_source, **oc.usage} if oc.usage else "unknown"
            notes = list(oc.notes)
            if r.stdout_truncated:
                notes.append(f"stored event log truncated at {lim.max_stdout_bytes} bytes; all events were still checked")
            base = {"exit_code": r.exit_code, "usage": usage}
            arts = self._artifacts(ws)
            if r.launch_error:
                self.store.finish_job(job_id, "failed", error=r.launch_error, result={"artifacts": arts, "notes": notes})
                return
            if r.cancelled:
                self.store.finish_job(job_id, "cancelled", error="cancelled by caller; partial output preserved",
                                      result={"artifacts": arts, "notes": notes}, **base)
                return
            if r.timed_out:
                self.store.finish_job(job_id, "timed_out", error=f"no result within {lim.timeout_s:.0f}s; worker killed, not retried",
                                      result={"artifacts": arts, "notes": notes}, **base)
                return
            if r.exit_code != 0 or oc.failure:
                reason = oc.failure or f"worker exited with code {r.exit_code}"
                self.store.finish_job(job_id, "failed", error=reason[:500], result={"artifacts": arts, "notes": notes}, **base)
                return
            if oc.tool_items:
                self.store.finish_job(job_id, "output_invalid",
                                      error=f"worker used tools, which this task does not allow: {oc.tool_items}",
                                      result={"artifacts": arts, "notes": notes}, **base)
                return
            if not oc.complete:
                self.store.finish_job(job_id, "output_invalid", error=oc.incomplete_reason,
                                      result={"artifacts": arts, "notes": notes}, **base)
                return
            if not oc.finished:
                self.store.finish_job(job_id, "output_invalid", error=oc.unfinished_reason,
                                      result={"artifacts": arts, "notes": notes}, **base)
                return
            if oc.final_output is not None:  # this worker returns its answer in the event stream
                (ws / "out" / "last_message.json").write_bytes(oc.final_output[: lim.max_output_bytes + 1])
            raw = _read_bounded(ws / "out" / "last_message.json", lim.max_output_bytes + 1)
            allowed = [c["id"] for c in s.manifest["contexts"]
                       if "rejected" not in c and c["type"] != "draft" and c["approval"] != "unreviewed"]
            gusten = task["output_contract"] == GUSTEN_CONTRACT
            try:
                out = validate_output(raw, allowed, lim.max_output_bytes, task["output_contract"], worker_output=gusten)
                if gusten:
                    check_out_tree(ws, preview=False)  # the worker may write out/build/ only
                    captured = False
                    if out.status == "draft" and self.cfg.build_screenshots:
                        try:
                            cancelled = await self._build_preview(ws, cancel)
                            captured = True
                        except BuildFileError as error:
                            notes.append(f"Optional screenshots unavailable: {error}")
                            cancelled = False
                        if cancelled:
                            self.store.finish_job(job_id, "cancelled", error="cancelled by caller during the build preview; partial output preserved",
                                                  result={"artifacts": arts, "notes": notes}, **base)
                            return
                        if captured:
                            notes.append("screenshots rendered by Relay after the worker exited")
                    out = seal_build(ws, out, screenshots=captured)  # Relay hashes every build file and screenshot itself
                    check_out_tree(ws)
                    verify_build_files(ws, out)
            except (ContractViolation, BuildFileError) as e:
                self.store.finish_job(job_id, "output_invalid", error=str(e), result={"artifacts": arts, "notes": notes}, **base)
                return
            strategy_path = ws / "out" / "strategy.json"
            draft = out.model_dump_json(indent=2).encode("utf-8")
            strategy_path.write_bytes(draft)
            # The hash of the validated draft: get_full_draft returns the file only while it still matches.
            self.store.finish_job(job_id, "succeeded", result={"artifacts": self._artifacts(ws), "notes": notes,
                                                               "thread_id": oc.run_id, "model": oc.model, "summary": _summary(out, lim.max_summary_chars),
                                                               "full_draft_sha256": hashlib.sha256(draft).hexdigest(),
                                                               "full_draft_chars": len(draft.decode("utf-8"))},
                                  **base)
        except Exception as e:  # never leave a job silently "running"
            self.store.finish_job(job_id, "failed", error=f"relay error: {type(e).__name__}")
        finally:
            if self.cfg.isolation == "linux-container":
                # Killing the local sudo/helper process does not always stop the container.
                await asyncio.to_thread(container_mod.kill_task_container, self.cfg, task["id"])
            self._cancel.pop(job_id, None)

    async def _build_preview(self, ws: Path, cancel: asyncio.Event) -> bool:
        """Gusten, after the worker has exited: Relay runs the fixed preview command (no worker-supplied
        arguments) to render out/preview/. Returns True if cancelled; raises BuildFileError on any failure."""
        lim = self.cfg.limits
        try:
            argv, env = preview_command(self.cfg, ws)
        except ValueError as e:
            raise BuildFileError(f"the build preview could not run: {e}") from None
        r = await run_process(argv, stdin=b"", cwd=ws, env=env, timeout_s=PREVIEW_TIMEOUT_S, max_stdout=64_000,
                              max_stderr=lim.max_stderr_bytes, cancel=cancel, grace_s=lim.cancel_grace_s)
        if r.cancelled:
            return True
        if r.launch_error or r.timed_out or r.exit_code != 0:
            # Only relay-build-preview's own fixed messages are shown; anything else is reduced to the exit code.
            last = (r.stderr_tail.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
            why = (last[len("relay-build-preview: "):][:200] if last.startswith("relay-build-preview: ")
                   else "timed out" if r.timed_out else r.launch_error or f"exit code {r.exit_code}")
            raise BuildFileError(f"the build preview failed: {why}")
        return False

    def _artifacts(self, ws: Path) -> list[dict]:
        out = []
        for name in ("manifest.json", "prompt.md", "out/events.jsonl", "out/stderr_tail.txt",
                     "out/last_message.json", "out/strategy.json"):
            p = ws / name
            if p.is_file():
                out.append({"path": self._rel(p), "bytes": p.stat().st_size})
        return out

    # --- status / result / cancel -------------------------------------------
    def _job(self, job_id: str, caller: str) -> dict:
        j = self.store.get_job(job_id) if isinstance(job_id, str) else None
        t = self.store.get_task(j["task_id"]) if j else None
        if j is None or t is None or not isinstance(caller, str) or t["caller"] != caller:
            raise RelayError(NOT_FOUND_JOB)
        return j

    def get_status(self, job_id: str, caller: str) -> dict:
        j = self._job(job_id, caller)
        elapsed = None
        if j["started_at"]:
            elapsed = round((j["finished_at"] or time.time()) - j["started_at"], 1)
        return {"job_id": j["id"], "task_id": j["task_id"], "state": j["state"], "error": j["error"],
                "exit_code": j["exit_code"], "elapsed_s": elapsed, "timeout_s": self.cfg.limits.timeout_s,
                "usage": j["usage"] if j["usage"] is not None else ("unknown" if j["state"] not in ACTIVE_STATES else None)}

    def get_result(self, job_id: str, caller: str) -> dict:
        j = self._job(job_id, caller)
        if j["state"] in ACTIVE_STATES:
            raise RelayError(f"job is still {j['state']}; call get_status")
        res = j["result"] or {}
        extra = {}
        if j["state"] == "succeeded" and self.store.get_task(j["task_id"])["output_contract"] == GUSTEN_CONTRACT:
            from . import ghl_acceptance
            try:  # what get_build_file(file_index) serves, from the hash-pinned draft
                extra["build_file_index"] = build_file_list(json.loads(self._pinned_draft(j, 0)[0]))
            except RelayError as e:
                extra["build_file_index_error"] = str(e)
            # Never from the worker: only a recorded browser validation of the GHL page can change it.
            extra["ghl_acceptance"] = ghl_acceptance.read(self.cfg, self.store, j)
            if self.cfg.preview_root is not None:
                from .previews import links
                extra["live_previews"] = links(self.cfg.preview_root, self.cfg.preview_base_url, caller, job_id)
        return {"job_id": j["id"], "task_id": j["task_id"], "state": j["state"], "error": j["error"], **extra,
                "summary": res.get("summary"), "artifacts": res.get("artifacts", []), "notes": res.get("notes", []),
                "model": res.get("model"),
                "usage": j["usage"] if j["usage"] is not None else "unknown",
                "review_status": "draft, pending Russell/Jame review" if j["state"] == "succeeded" else None}

    def publish_build_preview(self, job_id: str, caller: str, preview_id: str | None = None) -> dict:
        from . import previews
        if self.cfg.preview_root is None:
            raise RelayError("live preview hosting is not configured")
        j = self._job(job_id, caller)
        task = self.store.get_task(j["task_id"])
        if task["output_contract"] != GUSTEN_CONTRACT:
            raise RelayError("only Gusten build jobs have live previews")
        text, digest = self._pinned_draft(j, 0)
        try:
            draft = GustenBuild.model_validate_json(text)
            return previews.publish(self.cfg.preview_root, self.cfg.preview_base_url, caller, job_id,
                                    digest, self.workspace(j["task_id"]), draft, preview_id)
        except (ValueError, OSError) as error:
            raise RelayError(f"preview not published: {error}") from None

    def revoke_build_preview(self, preview_id: str, caller: str) -> dict:
        from . import previews
        if self.cfg.preview_root is None:
            raise RelayError("live preview hosting is not configured")
        try:
            return previews.revoke(self.cfg.preview_root, preview_id, caller)
        except (ValueError, OSError) as error:
            raise RelayError(f"preview not revoked: {error}") from None

    def get_full_draft(self, job_id: str, caller: str, offset: int = 0) -> dict:
        """The complete validated draft of the caller's own succeeded job, one bounded page at a time.
        No path is accepted: only the job's out/strategy.json, and only while it matches the hash
        recorded when Relay validated it."""
        j = self._job(job_id, caller)
        text, want = self._pinned_draft(j, offset)
        return {"job_id": j["id"], "task_id": j["task_id"], "sha256": want, **_page(text, offset, "draft"),
                "review_status": "draft, pending review; not approved for publishing"}

    def _pinned_draft(self, j: dict, offset: int) -> tuple[str, str]:
        """The validated draft text of a succeeded job, only while it matches the recorded hash."""
        if j["state"] != "succeeded":
            raise RelayError(f"job is {j['state']}; only a succeeded job has a validated draft")
        want = (j["result"] or {}).get("full_draft_sha256")
        if not want:
            raise RelayError("this job has no recorded full draft")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise RelayError("offset must be a non-negative integer")
        limit = 4 * self.cfg.limits.max_output_bytes  # validated output plus JSON indentation
        try:
            fd = os.open(self.workspace(j["task_id"]) / "out" / "strategy.json", os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise RelayError("the full draft is no longer available") from None
        with os.fdopen(fd, "rb") as f:
            raw = f.read(limit + 1)
        if len(raw) > limit or hashlib.sha256(raw).hexdigest() != want:
            raise RelayError("the stored draft no longer matches the validated draft; not returned")
        return raw.decode("utf-8"), want

    def get_build_file(self, job_id: str, caller: str, file_index: int, offset: int = 0) -> tuple[dict, bytes | None]:
        """One preview file of the caller's own succeeded Gusten job. No path is accepted: file_index picks an
        entry of the validated (hash-pinned) draft's file list (build_files, then preview.screenshots), served
        only while its bytes still match. Text comes back in pages; images whole."""
        j = self._job(job_id, caller)
        task = self.store.get_task(j["task_id"])
        if task["output_contract"] != GUSTEN_CONTRACT:
            raise RelayError("this job has no build files")
        text, draft_sha = self._pinned_draft(j, offset)
        files = build_file_list(json.loads(text))
        if type(file_index) is not int or not 0 <= file_index < len(files):
            raise RelayError(f"file_index is not a validated build file or screenshot of this job ({len(files)} listed)")
        path, want = files[file_index]["path"], files[file_index]["sha256"]
        try:
            raw = read_build_file(self.workspace(j["task_id"]), path)
        except BuildFileError:
            raise RelayError("the build file is no longer available") from None
        digest = hashlib.sha256(raw).hexdigest()
        if digest != want:
            raise RelayError("the stored build file no longer matches the validated build; not returned")
        meta = {"job_id": j["id"], "task_id": j["task_id"], "file_index": file_index, "path": path, "sha256": digest, "bytes": len(raw),
                "draft_sha256": draft_sha, "review_status": "design preview only; not published, final page is built with native GHL elements"}
        fmt = IMAGE_SUFFIXES.get(Path(path).suffix.lower())
        if fmt:
            if offset:
                raise RelayError("offset applies to text files only")
            return {**meta, "kind": "image", "mime_type": f"image/{fmt}"}, raw
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise RelayError("the build file is not UTF-8 text") from None
        return {**meta, "kind": "text", **_page(body, offset, "file")}, None

    async def cancel_job(self, job_id: str, caller: str) -> dict:
        j = self._job(job_id, caller)
        if j["state"] not in ACTIVE_STATES:
            return {"job_id": job_id, "state": j["state"], "cancelled": False, "reason": "job is not active"}
        ev = self._cancel.get(job_id)
        if ev is None:
            raise RelayError("job is not owned by this relay process")
        self.store.update_job(job_id, state="cancelling")
        ev.set()
        run = self._runs.get(job_id)
        if run:
            await asyncio.wait({run}, timeout=self.cfg.limits.cancel_grace_s + 5)
        return {"job_id": job_id, "state": self._job(job_id, caller)["state"], "cancelled": True}

    async def wait(self, job_id: str, caller: str, timeout: float = 30) -> dict:
        """Test/CLI helper: wait for a job started by this process."""
        run = self._runs.get(job_id)
        if run:
            await asyncio.wait({run}, timeout=timeout)
        return self.get_status(job_id, caller)

    async def aclose(self) -> None:
        for jid, ev in list(self._cancel.items()):
            ev.set()
        if self._runs:
            await asyncio.wait(set(self._runs.values()), timeout=self.cfg.limits.cancel_grace_s + 5)
        self.close()

    def close(self) -> None:
        if self._lock_fd is not None:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            os.close(self._lock_fd)
            self._lock_fd = None


def build_file_list(draft: dict) -> list[dict]:
    """The files get_build_file serves, in index order: build_files, then preview.screenshots."""
    return ([{"file_index": i, "path": f["path"], "sha256": f["sha256"], "kind": "build_file"}
             for i, f in enumerate(draft["build_files"])]
            + [{"file_index": len(draft["build_files"]) + i, "path": s["path"], "sha256": s["sha256"], "kind": f"screenshot:{s['viewport']}"}
               for i, s in enumerate(draft["preview"]["screenshots"])])


def _page(text: str, offset: int, what: str) -> dict:
    if offset > len(text) or (offset == len(text) and text):
        raise RelayError(f"offset is past the end of the {what} ({len(text)} characters)")
    chunk = text[offset:offset + FULL_DRAFT_PAGE_CHARS]
    end = offset + len(chunk)
    return {"total_chars": len(text), "offset": offset, "next_offset": end if end < len(text) else None,
            "complete": end >= len(text), "content": chunk}


def _read_bounded(p: Path, n: int) -> bytes:
    try:
        with p.open("rb") as f:
            return f.read(n)
    except FileNotFoundError:
        return b""


def _summary(out, max_chars: int) -> dict:
    if not hasattr(out, "page_flow"):
        full = out.model_dump()
        encoded = json.dumps(full, ensure_ascii=False)
        if len(encoded) <= max_chars:
            return full
        # The complete validated draft remains in out/strategy.json. Never silently cut copy.
        summary = {"review_notice": out.review_notice, "truncated": True,
                   "full_draft_artifact": "out/strategy.json", "full_draft_tool": "get_full_draft", "content_preview": ""}
        room = max_chars - len(json.dumps(summary, ensure_ascii=False)) - 20
        # JSON escaping can expand text; bound the final serialised summary, too.
        summary["content_preview"] = encoded[:max(0, room)]
        while len(json.dumps(summary, ensure_ascii=False)) > max_chars:
            summary["content_preview"] = summary["content_preview"][:-100]
        return summary
    s = {
        "objective": out.objective,
        "page_flow": out.page_flow,
        "section_count": len(out.sections),
        "missing_inputs": out.missing_inputs,
        "assumption_count": len(out.assumptions),
        "approved_source_references": out.approved_source_references,
        "handoff_summary": out.handoff_summary,
        "review_notice": out.review_notice,
    }
    while len(json.dumps(s)) > max_chars and (s["missing_inputs"] or s["page_flow"]):
        key = "missing_inputs" if len(s["missing_inputs"]) >= len(s["page_flow"]) else "page_flow"
        s[key] = s[key][:-1]
        s["truncated"] = True
    if len(json.dumps(s)) > max_chars:
        s["handoff_summary"] = s["handoff_summary"][: max(200, max_chars // 4)]
        s["truncated"] = True
    return s
