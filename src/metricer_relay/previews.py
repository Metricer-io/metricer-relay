"""Isolated, expiring capability-link hosting of sealed build files; never serves a task folder.

Only the authenticated Relay caller (or a trusted local operator) can publish/update/revoke.
The HTTP process needs read-only access to this export root, no Relay DB or credentials.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from .content import GUSTEN_CONTRACT, MAX_BUILD_FILE_BYTES, PREVIEW_INDEX, GustenBuild, read_build_file
from .registry import _read_confined

PREVIEW_ID = re.compile(r"preview_[0-9a-f]{24}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
TTL = 7 * 86400
MAX_TOTAL = 25_000_000
MIMES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
         ".json": "application/json", ".txt": "text/plain", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".webp": "image/webp"}
HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow, noarchive", "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    # Opaque origin: no cookies/storage/service workers shared with Relay or other previews.
    # Local JS interactions work; live requests, forms, embeds and popups do not.
    "Content-Security-Policy": "sandbox allow-scripts allow-forms; default-src 'none'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'none'; "
    "form-action 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'",
    # Opaque sandbox origins need CORS for local module scripts and fonts. No credentialed CORS.
    "Access-Control-Allow-Origin": "*",
}
HEADERS["X-Frame-Options"] = "SAMEORIGIN"


class PreviewError(ValueError):
    pass


def validate_base_url(url: str) -> str:
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.path not in ("", "/") or u.query or u.fragment:
        raise PreviewError("preview base URL must be a dedicated HTTPS origin")
    return url.rstrip("/")


def _index(root: Path) -> dict:
    try:
        return json.loads(_read_confined(root, "index.json", 2_000_000, "preview index"))
    except FileNotFoundError:
        return {}
    except Exception:
        # _read_confined deliberately wraps missing files too.
        if not (root / "index.json").exists() and not (root / "index.json").is_symlink():
            return {}
        raise PreviewError("preview index unavailable") from None


def _save(root: Path, entries: dict) -> None:
    raw = json.dumps(entries, sort_keys=True).encode()
    if len(raw) > 2_000_000:
        raise PreviewError("preview registry capacity reached")
    fd, name = tempfile.mkstemp(prefix=".index-", dir=root)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o640)
        os.replace(name, root / "index.json")
    finally:
        Path(name).unlink(missing_ok=True)


def _result(pid: str, row: dict, base_url: str) -> dict:
    return {"preview_id": pid, "url": f"{base_url}/p/{row['token']}/", "job_id": row["job_id"],
            "draft_sha256": row["draft_sha256"], "revision": row["revision"], "expires_at": row["expires_at"],
            "access": "Anyone with this secret link can view until expiry or revocation. Draft only; no live submissions."}


def publish(root: Path, base_url: str, owner: str, job_id: str, draft_sha: str, workspace: Path,
            draft: GustenBuild, preview_id: str | None = None) -> dict:
    base_url = validate_base_url(base_url)
    if draft.status != "draft" or not draft.build_files:
        raise PreviewError("only a completed draft build can be previewed")
    root.mkdir(parents=True, exist_ok=True, mode=0o750)
    # Serialize updates and owner checks. Workers cannot reach the export root.
    fd = os.open(root / ".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        entries = _index(root)
        if preview_id is not None:
            if not PREVIEW_ID.fullmatch(preview_id) or preview_id not in entries or entries[preview_id]["owner"] != owner:
                raise PreviewError("unknown preview for this caller")
        else:
            preview_id = next((p for p, r in entries.items() if r["owner"] == owner and r["job_id"] == job_id
                               and r["draft_sha256"] == draft_sha and not r["revoked"]), None)
        old = entries.get(preview_id, {})
        pid = preview_id or "preview_" + secrets.token_hex(12)
        revision = secrets.token_hex(16)
        destination = root / "releases" / pid / revision
        destination.mkdir(parents=True, mode=0o750)
        files, total = {}, 0
        for item in draft.build_files:
            raw = read_build_file(workspace, item.path)
            digest = hashlib.sha256(raw).hexdigest()
            if len(raw) != item.bytes or digest != item.sha256:
                raise PreviewError("build changed since validation; not published")
            total += len(raw)
            if total > MAX_TOTAL:
                raise PreviewError("preview exceeds 25 MB")
            relative = item.path.removeprefix("out/build/")
            if Path(relative).suffix.lower() not in MIMES:
                raise PreviewError("unsupported preview file type")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            outfd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            with os.fdopen(outfd, "wb") as f:
                f.write(raw)
            files[relative] = {"sha256": digest, "bytes": len(raw)}
        if "index.html" not in files:
            raise PreviewError("preview requires index.html")
        row = {"owner": owner, "token": (old.get("token") if not old.get("revoked") else None) or secrets.token_urlsafe(32), "job_id": job_id,
               "draft_sha256": draft_sha, "revision": revision, "files": files,
               "expires_at": int(time.time()) + TTL, "revoked": False}
        entries[pid] = row
        _save(root, entries)  # one atomic pointer switch, after every new file is sealed
        return _result(pid, row, base_url)
    finally:
        os.close(fd)


def revoke(root: Path, preview_id: str, owner: str) -> dict:
    fd = os.open(root / ".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        entries = _index(root)
        if preview_id not in entries or entries[preview_id]["owner"] != owner:
            raise PreviewError("unknown preview for this caller")
        entries[preview_id]["revoked"] = True
        _save(root, entries)
        return {"preview_id": preview_id, "revoked": True}
    finally:
        os.close(fd)


def links(root: Path, base_url: str, owner: str, job_id: str) -> list[dict]:
    return [_result(p, r, base_url) for p, r in _index(root).items() if r["owner"] == owner and r["job_id"] == job_id
            and not r["revoked"] and r["expires_at"] > time.time()]


def app(root: Path):
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route

    async def serve(request):
        token = request.path_params["token"]
        relative = request.path_params.get("file") or "index.html"
        if not TOKEN.fullmatch(token) or any(p in ("", ".", "..") or p.startswith(".") for p in relative.split("/")):
            return Response(status_code=404, headers=HEADERS)
        try:
            entries = _index(root)
            found = next(((p, r) for p, r in entries.items() if secrets.compare_digest(r["token"], token)), None)
            if not found:
                return Response(status_code=404, headers=HEADERS)
            pid, row = found
            item = row["files"].get(relative)
            if row["revoked"] or row["expires_at"] <= time.time() or item is None:
                return Response(status_code=404, headers=HEADERS)
            raw = _read_confined(root, f"releases/{pid}/{row['revision']}/{relative}", MAX_BUILD_FILE_BYTES, "preview file")
            if len(raw) != item["bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise PreviewError("export changed")
            return Response(raw, media_type=MIMES[Path(relative).suffix.lower()], headers=HEADERS)
        except Exception:
            return Response(status_code=404, headers=HEADERS)

    async def health(_request):
        return Response("ok", headers=HEADERS)

    async def view(request):
        # The trusted outer frame prevents generated JS from navigating the reviewer away or
        # opening an external page in the child frame. Generated code never runs in this origin.
        token = request.path_params["token"]
        if not TOKEN.fullmatch(token):
            return Response(status_code=404, headers=HEADERS)
        row = next((r for r in _index(root).values() if secrets.compare_digest(r["token"], token)), None)
        if not row or row["revoked"] or row["expires_at"] <= time.time():
            return Response(status_code=404, headers=HEADERS)
        headers = {**HEADERS, "X-Frame-Options": "DENY", "Content-Security-Policy":
                   "default-src 'none'; frame-src 'self'; style-src 'unsafe-inline'; "
                   "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}
        html = ('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>Metricer draft preview</title><style>html,body{height:100%;margin:0}body{display:flex;'
                'flex-direction:column}header{font:12px system-ui;padding:8px 12px;background:#171322;color:white}'
                'iframe{border:0;flex:1;width:100%}</style></head><body>'
                '<header>Draft preview · interactions are local only</header>'
                f'<iframe title="Landing page preview" sandbox="allow-scripts allow-forms" '
                f'src="/files/{token}/index.html"></iframe></body></html>')
        return Response(html, media_type="text/html", headers=headers)

    return Starlette(routes=[Route("/healthz", health), Route("/p/{token}/", view),
                             Route("/files/{token}/{file:path}", serve)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    sub = parser.add_subparsers(dest="cmd", required=True)
    server = sub.add_parser("serve")
    server.add_argument("--port", type=int, default=8767)
    pub = sub.add_parser("publish-job")
    pub.add_argument("--config", type=Path, required=True)
    pub.add_argument("--job-id", required=True)
    pub.add_argument("--caller", required=True)
    pub.add_argument("--base-url", required=True)
    pub.add_argument("--preview-id")
    rev = sub.add_parser("revoke")
    rev.add_argument("--preview-id", required=True)
    rev.add_argument("--caller", required=True)
    args = parser.parse_args()
    if args.cmd == "serve":
        import uvicorn
        uvicorn.run(app(args.root), host="127.0.0.1", port=args.port, access_log=False, server_header=False)
    elif args.cmd == "revoke":
        print(json.dumps(revoke(args.root, args.preview_id, args.caller)))
    else:
        from .config import load_config
        from .ghl_acceptance import pinned_draft
        from .store import Store
        cfg = load_config(args.config)
        store = Store(cfg.db_path)
        job = store.get_job(args.job_id)
        task = store.get_task(job["task_id"]) if job else None
        if not task or task["caller"] != args.caller or task["output_contract"] != GUSTEN_CONTRACT:
            raise PreviewError("unknown build job for this caller")
        draft, digest = pinned_draft(cfg, store, job)
        print(json.dumps(publish(args.root, args.base_url, args.caller, args.job_id, digest,
                                 cfg.data_dir / "tasks" / task["id"], draft, args.preview_id)))


if __name__ == "__main__":
    main()
