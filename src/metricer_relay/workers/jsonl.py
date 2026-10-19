"""Shared pieces for worker event streams: an incremental JSONL reader and the
worker-neutral Outcome the service checks."""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class Outcome:
    """What a worker's event stream proved. The service applies the same checks to every worker."""

    complete: bool                      # every line parsed; nothing unparseable or oversize
    incomplete_reason: str              # error text when `complete` is False
    tool_items: dict[str, int]          # anything beyond a plain answer; must be empty
    failure: str | None                 # the worker reported an error
    finished: bool                      # the worker reported a completed turn
    unfinished_reason: str              # error text when `finished` is False
    usage: dict | None = None
    usage_source: str = ""
    run_id: str | None = None           # thread or session id reported by the worker
    model: str | None = None            # effective model, when the worker reports it
    final_output: bytes | None = None   # None: the worker wrote out/last_message.json itself
    notes: list[str] = field(default_factory=list)


class JsonlStream:
    """Incremental JSONL parser. It sees the whole stream even when the stored
    copy is truncated, holding at most one line (`max_line` bytes) in memory.
    Subclasses set `self.p` (with malformed_lines, oversize_lines, events) and implement `on_event`."""

    p: object

    def __init__(self, max_line: int):
        self.max_line = max_line
        self._buf = bytearray()
        self._skipping = False  # inside an oversize line, discarding until its newline

    def feed(self, chunk: bytes) -> None:
        start = 0
        while True:
            nl = chunk.find(b"\n", start)
            piece = chunk[start:] if nl < 0 else chunk[start:nl]
            if not self._skipping:
                self._buf += piece
                if len(self._buf) > self.max_line:
                    self._buf.clear()
                    self._skipping = True
                    self.p.oversize_lines += 1
            if nl < 0:
                return
            if not self._skipping:
                self._line(bytes(self._buf))
            self._buf.clear()
            self._skipping = False
            start = nl + 1

    def finish(self):
        if self._buf and not self._skipping:
            self._line(bytes(self._buf))
        self._buf.clear()
        return self.p

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if not line:
            return
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.p.malformed_lines += 1
            return
        if not isinstance(ev, dict):
            self.p.malformed_lines += 1
            return
        self.p.events += 1
        self.on_event(ev)

    def on_event(self, ev: dict) -> None:
        raise NotImplementedError

    def outcome(self) -> Outcome:
        raise NotImplementedError


def short(v: object, n: int = 300) -> str:
    s = v if isinstance(v, str) else json.dumps(v, default=str)
    return s[:n]
