"""SQLite state: tasks, inspected manifests and jobs.

Job rows are written before any process is launched. The active-job slot is
claimed inside `BEGIN IMMEDIATE`, so two concurrent starts (even from two
processes sharing the database) cannot both launch. Nothing is retried.

Tasks belong to the caller that submitted them; idempotency keys are scoped
per caller. A worker that may have outlived a relay restart is recorded as an
orphan and blocks new starts until its process group is gone.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ACTIVE_STATES = ("starting", "running", "cancelling")
TERMINAL_STATES = ("succeeded", "failed", "timed_out", "cancelled", "interrupted", "output_invalid")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  role_id TEXT NOT NULL,
  worker TEXT NOT NULL,
  objective TEXT NOT NULL,
  context_ids TEXT NOT NULL,
  output_contract TEXT NOT NULL,
  caller TEXT NOT NULL,
  created_at REAL NOT NULL,
  UNIQUE (caller, idempotency_key)
);
CREATE TABLE IF NOT EXISTS manifests (
  hash TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  manifest TEXT NOT NULL,
  blocked INTEGER NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
  manifest_hash TEXT NOT NULL,
  state TEXT NOT NULL,
  caller TEXT NOT NULL,
  workspace TEXT NOT NULL,
  pid INTEGER,
  exit_code INTEGER,
  error TEXT,
  usage TEXT,
  result TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  orphan_pid INTEGER
);
"""
SCHEMA_VERSION = 1


class StoreError(ValueError):
    pass


class SlotBusy(StoreError):
    pass


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            exists = c.execute("SELECT 1 FROM sqlite_master WHERE name='tasks'").fetchone() is not None
            if exists and version < 1:
                _migrate_v0(c)
            c.executescript(SCHEMA)
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            yield c
        finally:
            c.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    # --- tasks -----------------------------------------------------------
    def create_task(self, *, idempotency_key: str, request_hash: str, fields: dict[str, Any]) -> tuple[dict, bool]:
        """Return (task, created). Same key + same request returns the original task."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM tasks WHERE caller=? AND idempotency_key=?",
                            (fields["caller"], idempotency_key)).fetchone()
            if row is not None:
                if row["request_hash"] != request_hash:
                    raise StoreError("idempotency_key was already used for a different request")
                return _task(row), False
            tid = new_id("task")
            c.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    tid,
                    idempotency_key,
                    request_hash,
                    fields["role_id"],
                    fields["worker"],
                    fields["objective"],
                    json.dumps(fields["context_ids"]),
                    fields["output_contract"],
                    fields["caller"],
                    time.time(),
                ),
            )
            row = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            return _task(row), True

    def get_task(self, task_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _task(row) if row else None

    # --- manifests -------------------------------------------------------
    def save_manifest(self, task_id: str, mhash: str, manifest: dict, blocked: bool) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO manifests VALUES (?,?,?,?,?)",
                (mhash, task_id, json.dumps(manifest), int(blocked), time.time()),
            )

    def get_manifest(self, mhash: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM manifests WHERE hash=?", (mhash,)).fetchone()
        if row is None:
            return None
        return {"task_id": row["task_id"], "manifest": json.loads(row["manifest"]), "blocked": bool(row["blocked"])}

    # --- jobs ------------------------------------------------------------
    def claim_job(self, *, task_id: str, manifest_hash: str, caller: str, workspace: str, max_active: int) -> dict:
        """Persist a job in state 'starting', or refuse. Runs before any launch."""
        with self._tx() as c:
            existing = c.execute("SELECT id, state FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if existing is not None:
                raise StoreError(
                    f"task already has job {existing['id']} ({existing['state']}); submit a new task to run again"
                )
            q = f"SELECT COUNT(*) FROM jobs WHERE state IN ({','.join('?' * len(ACTIVE_STATES))}) OR orphan_pid IS NOT NULL"
            active = c.execute(q, ACTIVE_STATES).fetchone()[0]
            if active >= max_active:
                raise SlotBusy("another job is active; only one job may run at a time")
            jid = new_id("job")
            c.execute(
                "INSERT INTO jobs (id, task_id, manifest_hash, state, caller, workspace, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (jid, task_id, manifest_hash, "starting", caller, workspace, time.time()),
            )
            return _job(c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        for k in ("usage", "result"):
            if k in fields and fields[k] is not None:
                fields[k] = json.dumps(fields[k])
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def finish_job(self, job_id: str, state: str, **fields: Any) -> bool:
        """Move an active job to a terminal state. Returns False if it was already terminal."""
        assert state in TERMINAL_STATES
        for k in ("usage", "result"):
            if k in fields and fields[k] is not None:
                fields[k] = json.dumps(fields[k])
        fields.update(state=state, finished_at=time.time())
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as c:
            cur = c.execute(
                f"UPDATE jobs SET {cols} WHERE id=? AND state IN ({','.join('?' * len(ACTIVE_STATES))})",
                (*fields.values(), job_id, *ACTIVE_STATES),
            )
            return cur.rowcount == 1

    def get_job(self, job_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job(row) if row else None

    def get_job_for_task(self, task_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE task_id=?", (task_id,)).fetchone()
        return _job(row) if row else None

    def mark_interrupted(self) -> list[str]:
        """On startup: any job still marked active did not finish under this process.
        Its worker pid (also its process group id) is kept as `orphan_pid` until it is confirmed gone."""
        with self._tx() as c:
            q = f"SELECT id, pid FROM jobs WHERE state IN ({','.join('?' * len(ACTIVE_STATES))})"
            rows = c.execute(q, ACTIVE_STATES).fetchall()
            for r in rows:
                note = "relay restarted while this job was active; outcome unknown, not retried"
                if r["pid"]:
                    note += f" (worker pid was {r['pid']})"
                c.execute(
                    "UPDATE jobs SET state='interrupted', error=?, finished_at=?, orphan_pid=? WHERE id=?",
                    (note, time.time(), r["pid"], r["id"]),
                )
        return [r["id"] for r in rows]

    def orphans(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, orphan_pid FROM jobs WHERE orphan_pid IS NOT NULL").fetchall()
        return [{"job_id": r["id"], "pid": r["orphan_pid"]} for r in rows]

    def clear_orphan(self, job_id: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE jobs SET orphan_pid=NULL WHERE id=?", (job_id,))


def group_alive(pgid: int) -> bool:
    """True if any process is still in this process group (each worker leads its own group)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists but belongs to someone else: fail closed
    return True


def _migrate_v0(c: sqlite3.Connection) -> None:
    """v0 -> v1: idempotency keys become unique per caller; jobs gain orphan_pid.
    Follows SQLite's table-rebuild procedure (foreign keys off while tables are swapped)."""
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("BEGIN IMMEDIATE")
    try:
        c.execute("""CREATE TABLE tasks_v1 (
  id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, role_id TEXT NOT NULL,
  worker TEXT NOT NULL, objective TEXT NOT NULL, context_ids TEXT NOT NULL, output_contract TEXT NOT NULL,
  caller TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE (caller, idempotency_key))""")
        c.execute("INSERT INTO tasks_v1 SELECT id, idempotency_key, request_hash, role_id, worker, objective,"
                  " context_ids, output_contract, caller, created_at FROM tasks")
        c.execute("DROP TABLE tasks")
        c.execute("ALTER TABLE tasks_v1 RENAME TO tasks")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
            cols = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
            if "orphan_pid" not in cols:
                c.execute("ALTER TABLE jobs ADD COLUMN orphan_pid INTEGER")
        bad = c.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise StoreError(f"database migration found {len(bad)} broken references; nothing changed")
        c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    finally:
        c.execute("PRAGMA foreign_keys=ON")


def _task(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["context_ids"] = json.loads(d["context_ids"])
    return d


def _job(row: sqlite3.Row) -> dict:
    d = dict(row)
    for k in ("usage", "result"):
        if d.get(k):
            d[k] = json.loads(d[k])
    return d
