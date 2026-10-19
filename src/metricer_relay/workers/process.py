"""Run one worker process: fixed argv, no shell, own process group, hard timeout,
bounded output capture, cancel by killing the whole group."""

from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class ProcessResult:
    exit_code: int | None
    stdout: bytes
    stdout_truncated: bool
    stderr_tail: bytes
    timed_out: bool = False
    cancelled: bool = False
    launch_error: str | None = None
    notes: list[str] = field(default_factory=list)


async def _drain(stream: asyncio.StreamReader, limit: int, sink: Path | None, keep_tail: bool,
                 on_chunk: Callable[[bytes], None] | None = None) -> tuple[bytes, bool]:
    """Read everything (so the child never blocks on a full pipe) but keep at most `limit` bytes.
    Kept bytes are also appended to `sink` as they arrive, so partial output survives a cancel.
    `on_chunk` sees every byte, including those beyond the kept limit."""
    kept = bytearray()
    truncated = False
    f = sink.open("ab") if sink else None
    try:
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            if on_chunk:
                on_chunk(chunk)
            if keep_tail:
                kept += chunk
                if len(kept) > limit:
                    del kept[: len(kept) - limit]
                    truncated = True
                continue
            room = limit - len(kept)
            if room > 0:
                part = chunk[:room]
                kept += part
                if f:
                    f.write(part)
                    f.flush()
            if len(chunk) > max(room, 0):
                truncated = True
    finally:
        if f:
            f.close()
    return bytes(kept), truncated


def _kill_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


async def run_process(
    argv: list[str],
    *,
    stdin: bytes,
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
    max_stdout: int,
    max_stderr: int,
    cancel: asyncio.Event,
    grace_s: float,
    stdout_sink: Path | None = None,
    on_stdout: Callable[[bytes], None] | None = None,
    on_started: Callable[[int], None] | None = None,
) -> ProcessResult:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd),
            env=env,
            start_new_session=True,  # own process group, so cancel/timeout kill every child
            close_fds=True,
        )
    except OSError as e:
        return ProcessResult(None, b"", False, b"", launch_error=f"could not start worker: {e.strerror or type(e).__name__}")

    if on_started:
        on_started(proc.pid)
    pgid = proc.pid

    async def feed() -> None:
        try:
            assert proc.stdin
            proc.stdin.write(stdin)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    out_t = asyncio.create_task(_drain(proc.stdout, max_stdout, stdout_sink, keep_tail=False, on_chunk=on_stdout))
    err_t = asyncio.create_task(_drain(proc.stderr, max_stderr, None, keep_tail=True))
    feed_t = asyncio.create_task(feed())
    wait_t = asyncio.create_task(proc.wait())
    cancel_t = asyncio.create_task(cancel.wait())

    timed_out = cancelled = False
    done, _ = await asyncio.wait({wait_t, cancel_t}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    if wait_t not in done:
        if cancel_t in done:
            cancelled = True
        else:
            timed_out = True
        _kill_group(pgid, signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(wait_t), grace_s)
        except asyncio.TimeoutError:
            _kill_group(pgid, signal.SIGKILL)
            await wait_t
    else:
        # The leader exited; make sure nothing it spawned keeps running.
        _kill_group(pgid, signal.SIGKILL)
    cancel_t.cancel()
    feed_t.cancel()
    stdout, truncated = await out_t
    stderr_tail, _ = await err_t
    return ProcessResult(
        exit_code=proc.returncode,
        stdout=stdout,
        stdout_truncated=truncated,
        stderr_tail=stderr_tail,
        timed_out=timed_out,
        cancelled=cancelled,
    )
