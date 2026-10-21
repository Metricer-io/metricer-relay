"""Context registry: the only way a file can reach a worker.

`registry.toml` lives in the approved context root. Each entry names one file,
the roles allowed to use it, its source and version, the expected SHA-256 of
its content, an approval label and a type. Files not listed are never read.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

CONTEXT_TYPES = ("instruction", "skill", "business_fact", "personal_fact", "reference", "draft")
# Types whose text may be placed in the prompt as instructions to the worker.
INSTRUCTION_TYPES = ("instruction", "skill")
APPROVALS = ("approved", "unreviewed", "synthetic")
# Package-level state. A real (non-synthetic) package can be inspected while "draft"
# but only an "approved" package can be run. A missing status means "draft".
PACKAGE_STATUSES = ("draft", "approved")
ROLES = ("russell", "jp", "garyvee", "jame-preneur", "gusten")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class RegistryError(ValueError):
    """Raised for a malformed registry; messages are safe to show callers."""


class ContextRejected(ValueError):
    """Raised when one selected context fails a check."""

    def __init__(self, context_id: str, reason: str):
        super().__init__(f"context {context_id!r} rejected: {reason}")
        self.context_id = context_id
        self.reason = reason


@dataclass(frozen=True)
class ContextEntry:
    id: str
    path: str
    type: str
    roles: tuple[str, ...]
    source: str
    version: str
    sha256: str
    approval: str


@dataclass(frozen=True)
class LoadedContext:
    entry: ContextEntry
    text: str
    size_bytes: int

    @property
    def is_instruction(self) -> bool:
        return self.entry.type in INSTRUCTION_TYPES


@dataclass(frozen=True)
class Registry:
    root: Path
    package_id: str
    package_version: str
    synthetic: bool
    status: str
    entries: dict[str, ContextEntry]

    def get(self, context_id: str, role_id: str) -> ContextEntry:
        e = self.entries.get(context_id)
        if e is None:
            raise ContextRejected(context_id, "unknown context id")
        if e.type == "personal_fact" and role_id != "jame-preneur":
            raise ContextRejected(context_id, "personal facts are restricted to jame-preneur")
        if role_id not in e.roles:
            raise ContextRejected(context_id, f"not permitted for role {role_id!r}")
        if e.type in INSTRUCTION_TYPES and e.approval == "unreviewed":
            raise ContextRejected(context_id, "unreviewed instructions or skills cannot be used")
        if self.synthetic != (e.approval == "synthetic"):
            raise ContextRejected(context_id, "approval label does not match the package's synthetic flag")
        return e

    def load(self, context_id: str, role_id: str, max_file_bytes: int) -> LoadedContext:
        e = self.get(context_id, role_id)
        data = _read_confined(self.root, e.path, max_file_bytes, context_id)
        digest = hashlib.sha256(data).hexdigest()
        if digest != e.sha256:
            raise ContextRejected(context_id, "content hash differs from the registry (file changed after approval)")
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ContextRejected(context_id, "file is not valid UTF-8") from None
        if "\x00" in text:
            raise ContextRejected(context_id, "file contains NUL characters")
        return LoadedContext(entry=e, text=text, size_bytes=len(data))


def load_registry(root: Path) -> Registry:
    root = Path(root)
    if root.is_symlink():
        raise RegistryError("context root must not be a symlink")
    root = root.resolve()
    reg_bytes = _read_confined(root, "registry.toml", 256_000, "registry.toml")
    try:
        raw = tomllib.loads(reg_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise RegistryError(f"registry.toml is invalid: {e}") from None

    pkg = raw.get("package", {})
    synthetic = pkg.get("synthetic")
    if not isinstance(synthetic, bool):
        raise RegistryError("[package] synthetic must be true or false")
    status = pkg.get("status", "draft")
    if status not in PACKAGE_STATUSES:
        raise RegistryError(f"[package] status must be one of {', '.join(PACKAGE_STATUSES)}")
    entries: dict[str, ContextEntry] = {}
    for i, item in enumerate(raw.get("context", [])):
        try:
            e = ContextEntry(
                id=str(item["id"]),
                path=str(item["path"]),
                type=str(item["type"]),
                roles=tuple(str(r) for r in item["roles"]),
                source=str(item["source"]),
                version=str(item["version"]),
                sha256=str(item["sha256"]).lower(),
                approval=str(item["approval"]),
            )
        except (KeyError, TypeError):
            raise RegistryError(f"context entry #{i + 1} is missing a required field") from None
        if not ID_RE.match(e.id):
            raise RegistryError(f"context entry #{i + 1}: invalid id")
        if e.id in entries:
            raise RegistryError(f"duplicate context id {e.id!r}")
        if e.type not in CONTEXT_TYPES:
            raise RegistryError(f"{e.id}: type must be one of {', '.join(CONTEXT_TYPES)}")
        if e.approval not in APPROVALS:
            raise RegistryError(f"{e.id}: approval must be one of {', '.join(APPROVALS)}")
        if not e.roles or any(r not in ROLES for r in e.roles):
            raise RegistryError(f"{e.id}: roles must be a non-empty subset of {', '.join(ROLES)}")
        if e.type == "personal_fact" and e.roles != ("jame-preneur",):
            raise RegistryError(f"{e.id}: personal_fact is restricted to jame-preneur only")
        if not re.fullmatch(r"[0-9a-f]{64}", e.sha256):
            raise RegistryError(f"{e.id}: sha256 must be 64 hex characters")
        entries[e.id] = e
    return Registry(
        root=root,
        package_id=str(pkg.get("id", "")),
        package_version=str(pkg.get("version", "")),
        synthetic=synthetic,
        status=status,
        entries=entries,
    )


def _read_confined(root: Path, rel: str, max_bytes: int, label: str) -> bytes:
    """Read root/rel refusing absolute paths, '..', symlinks anywhere on the path,
    non-regular files and oversize files. The file is opened with O_NOFOLLOW and
    re-checked by inode so a swap between check and open is detected."""
    if not rel or "\x00" in rel or "\\" in rel:
        raise ContextRejected(label, "invalid path")
    pp = PurePosixPath(rel)
    if pp.is_absolute() or any(part in ("..", ".", "") for part in pp.parts) or rel.startswith("~"):
        raise ContextRejected(label, "path escapes the approved root")
    cur = root
    for part in pp.parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            raise ContextRejected(label, "file not found") from None
        if stat.S_ISLNK(st.st_mode):
            raise ContextRejected(label, "symlinks are not allowed")
    if not stat.S_ISREG(st.st_mode):
        raise ContextRejected(label, "not a regular file")
    if st.st_size > max_bytes:
        raise ContextRejected(label, f"file is larger than {max_bytes} bytes")
    if os.path.commonpath([str(root), str(cur.resolve())]) != str(root):
        raise ContextRejected(label, "path escapes the approved root")
    fd = os.open(cur, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fst = os.fstat(fd)
        if (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
            raise ContextRejected(label, "file changed while being read")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise ContextRejected(label, f"file is larger than {max_bytes} bytes")
    return data


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
