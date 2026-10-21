"""FastMCP surface: six tools, nothing else. No shell, file, executable or credential tools."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import TokenVerifier
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from .config import RelayConfig
from .service import RelayError, TaskService

INSTRUCTIONS = (
    "Metricer Relay. Use only when Jame has explicitly opted a task into Relay. "
    "Flow: submit_task (relay_opt_in=true) -> inspect_context (review the manifest) -> "
    "start_job with the inspected manifest_hash -> get_status -> get_result (get_full_draft for the complete draft; get_build_file for Gusten preview files). For Gusten, publish_build_preview returns a secret review URL; pass its preview_id with a later job to update the same link. "
    "Each task runs at most once; nothing is retried. Results are drafts for human review. "
    "Tasks and jobs are visible only to the client that submitted them."
)
SCOPE = "relay"


class HashedTokenVerifier(TokenVerifier):
    """Bearer tokens checked against SHA-256 hashes in a local file (`client_id sha256hex` per line)."""

    def __init__(self, token_file: Path):
        super().__init__(required_scopes=[SCOPE])
        self._entries: list[tuple[str, bytes]] = []
        for line in Path(token_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            client_id, digest = line.split()
            self._entries.append((client_id, bytes.fromhex(digest)))
        if not self._entries:
            raise ValueError("token file has no entries")

    async def verify_token(self, token: str) -> AccessToken | None:
        presented = hashlib.sha256(token.encode("utf-8")).digest()
        match = None
        for client_id, digest in self._entries:  # compare against all entries, constant time each
            if hmac.compare_digest(presented, digest):
                match = client_id
        if match is None:
            return None
        return AccessToken(token="redacted", client_id=match, scopes=[SCOPE])


def new_token_line(client_id: str) -> tuple[str, str]:
    """Return (token shown once to the operator, line to store in the token file)."""
    if not client_id.replace("-", "").replace("_", "").isalnum():
        raise ValueError("client_id may contain only letters, digits, '-' and '_'")
    token = secrets.token_urlsafe(32)
    return token, f"{client_id} {hashlib.sha256(token.encode()).hexdigest()}"


def _caller() -> str:
    tok = get_access_token()
    if tok is None:
        return "local-operator"
    # OAuth clients are "oauth:<client_id>", so a registered client can never take an operator token's name.
    return tok.claims.get("relay_caller") or tok.client_id


def build_server(cfg: RelayConfig, *, http_auth: bool = False, service: TaskService | None = None) -> FastMCP:
    holder: dict[str, TaskService] = {}

    @asynccontextmanager
    async def lifespan(_app):
        svc = service or TaskService(cfg)
        holder["svc"] = svc
        try:
            yield
        finally:
            if service is None:
                await svc.aclose()

    if service is not None:
        holder["svc"] = service

    auth = None
    if http_auth and cfg.oauth is not None:
        from .oauth import RelayOAuthProvider

        static = HashedTokenVerifier(cfg.token_file) if cfg.token_file is not None and cfg.token_file.is_file() else None
        auth = RelayOAuthProvider(cfg.oauth, cfg.oauth_db_path, static_verifier=static)
    elif http_auth:
        if cfg.token_file is None or not cfg.token_file.is_file():
            raise ValueError("HTTP mode needs [http] token_file with at least one hashed token")
        auth = HashedTokenVerifier(cfg.token_file)

    mcp = FastMCP("metricer-relay", instructions=INSTRUCTIONS, auth=auth, lifespan=lifespan, mask_error_details=True)
    import os
    from .discovery_log import DiscoveryLog, window
    if http_auth and (until := window(os.environ)):
        mcp.add_middleware(DiscoveryLog(until))

    def svc() -> TaskService:
        return holder["svc"]

    def guarded(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except RelayError as e:
            raise ToolError(str(e)) from None

    @mcp.tool
    def submit_task(
        relay_opt_in: Annotated[bool, Field(description="Must be true: confirms Jame explicitly opted this task into Relay.")],
        role_id: Annotated[str, Field(description="russell, jp, garyvee (design brief only), jame-preneur, or gusten (funnel build preview); content roles require codex, gusten requires claude.", max_length=32)],
        objective: Annotated[str, Field(description="Task objective (a proposed test brief).", max_length=2000)],
        context_ids: Annotated[list[str], Field(description="Registry context ids to include.", max_length=20)],
        output_contract: Annotated[str, Field(description="Role contract: russell_strategy_v1, jp_copy_v1, gary_design_brief_v1, jame_story_v1, or gusten_funnel_build_v1.", max_length=64)],
        idempotency_key: Annotated[str, Field(description="Caller-chosen key; resubmitting the same key returns the same task.", max_length=128)],
        worker: Annotated[str, Field(description="codex or claude; Claude requires configured backend or operator-approved handoff.", max_length=32)] = "codex",
    ) -> dict:
        """Record an opted-in task. Launches nothing."""
        return guarded(svc().submit_task, relay_opt_in=relay_opt_in, role_id=role_id, worker=worker, objective=objective,
                       context_ids=context_ids, output_contract=output_contract, idempotency_key=idempotency_key,
                       caller=_caller())

    @mcp.tool
    def inspect_context(task_id: Annotated[str, Field(max_length=64)]) -> dict:
        """Show the exact manifest (context versions, hashes, approval labels, sizes, prompt preview, limits,
        missing inputs) and its manifest_hash. Launches nothing."""
        return guarded(svc().inspect_context, task_id, _caller())

    @mcp.tool
    async def start_job(task_id: Annotated[str, Field(max_length=64)],
                        manifest_hash: Annotated[str, Field(max_length=64)]) -> dict:
        """Start the single bounded run for an inspected manifest. Returns a job id immediately."""
        try:
            return await svc().start_job(task_id, manifest_hash, _caller())
        except RelayError as e:
            raise ToolError(str(e)) from None

    @mcp.tool
    def get_status(job_id: Annotated[str, Field(max_length=64)]) -> dict:
        """Job state, elapsed time, exit code and token usage (or 'unknown')."""
        return guarded(svc().get_status, job_id, _caller())

    @mcp.tool
    def get_result(job_id: Annotated[str, Field(max_length=64)]) -> dict:
        """Bounded summary and artifact references for a finished job."""
        return guarded(svc().get_result, job_id, _caller())

    @mcp.tool
    def get_full_draft(job_id: Annotated[str, Field(max_length=64)],
                       offset: Annotated[int, Field(ge=0, le=1_000_000, description="Character offset; use next_offset from the previous page.")] = 0) -> dict:
        """The complete validated draft for your own succeeded job, in pages of up to 12,000 characters.
        Join pages in order and check the sha256 (UTF-8 bytes) before using the draft. Drafts still need review."""
        return guarded(svc().get_full_draft, job_id, _caller(), offset)

    @mcp.tool
    def publish_build_preview(job_id: Annotated[str, Field(max_length=64)],
                              preview_id: Annotated[str | None, Field(max_length=64)] = None) -> dict:
        """Create a secret, expiring draft preview link from your validated Gusten build.
        Pass its preview_id with a later job to update the SAME link. Anyone holding the link can view it.
        Local interactions work; external requests and live submissions are blocked. No GHL publishing."""
        return guarded(svc().publish_build_preview, job_id, _caller(), preview_id)

    @mcp.tool
    def revoke_build_preview(preview_id: Annotated[str, Field(max_length=64)]) -> dict:
        """Immediately disable your draft preview link. Other callers cannot revoke it."""
        return guarded(svc().revoke_build_preview, preview_id, _caller())

    @mcp.tool
    def get_build_file(job_id: Annotated[str, Field(max_length=64)],
                       file_index: Annotated[int, Field(ge=0, le=99, description="Index into the validated draft's file list "
                                                        "(build_files, then preview.screenshots), as listed in get_result's build_file_index.")],
                       offset: Annotated[int, Field(ge=0, le=5_000_000, description="Character offset for text files; use next_offset from the previous page.")] = 0):
        """One preview file from your own succeeded Gusten build: text in pages of up to 12,000 characters,
        screenshots as the original PNG plus a base64 copy. Only listed, hash-matching files are served."""
        import base64
        import json
        from fastmcp.utilities.types import Image
        metadata, raw = guarded(svc().get_build_file, job_id, _caller(), file_index, offset)
        if raw is None:
            return metadata
        path = metadata["path"]
        block = {"relay_file": Path(path).name, "job_id": job_id, "path": path, "mime_type": metadata["mime_type"],
                 "bytes": len(raw), "sha256": metadata["sha256"], "encoding": "base64", "data": base64.b64encode(raw).decode()}
        metadata["download"] = {"files": [{k: block[k] for k in ("relay_file", "bytes", "sha256")}],
                                "verify": "base64-decode data from the text block with relay_file, save the bytes unchanged, "
                                          "then shasum -a 256 <file> must equal sha256"}
        return [json.dumps(metadata, ensure_ascii=False), Image(data=raw, format=metadata["mime_type"].split("/")[1]),
                json.dumps(block)]

    @mcp.tool
    async def cancel_job(job_id: Annotated[str, Field(max_length=64)]) -> dict:
        """Terminate the worker process group; partial output is preserved."""
        try:
            return await svc().cancel_job(job_id, _caller())
        except RelayError as e:
            raise ToolError(str(e)) from None

    if cfg.image_policy is not None:
        def images():
            from .images.jobs import ImageJobs
            return ImageJobs(svc(), cfg.image_policy)

        def image_guard(fn, **kw):
            try:
                return fn(**kw)
            except (ValueError, OSError, KeyError):
                raise ToolError("Image request refused; verify ownership, reviewed manifest and available original assets.") from None

        @mcp.tool
        def submit_image_request(design_job_id: str, slide_index: int, idempotency_key: str, relay_opt_in: bool) -> dict:
            """Prepare one draft image from your successful GaryVee design job. No generation yet. Zero-based slide_index."""
            return image_guard(images().submit, caller=_caller(), design_job_id=design_job_id, slide_index=slide_index,
                               idempotency_key=idempotency_key, relay_opt_in=relay_opt_in)

        @mcp.tool
        def start_image_request(image_id: str, manifest_hash: str) -> dict:
            """Queue the inspected image once. Uses the included subscription only; never retries or publishes."""
            return image_guard(images().start, image_id=image_id, manifest_hash=manifest_hash, caller=_caller())

        @mcp.tool
        def get_image_result(image_id: str):
            """Your draft image and usage, or pending/failed. Never accepts file paths or URLs."""
            from fastmcp.utilities.types import Image
            metadata, raw = image_guard(images().result, image_id=image_id, caller=_caller())
            if raw is None:
                return metadata
            import json
            # Clients that only show image blocks as a preview can still save the originals: each file is
            # also a one-line JSON text block holding its exact bytes in base64 (same bytes as get_image_file).
            files = [file_block(image_id, part) for part in ("png", "report")]
            metadata["download"] = {
                "files": [{k: f[k] for k in ("relay_file", "bytes", "sha256")} for f in files],
                "verify": "for each text block with relay_file: base64-decode data, save the bytes unchanged under "
                          "that name, then shasum -a 256 <file> must equal sha256; the PNG must be 1080x1350"}
            return [json.dumps(metadata, ensure_ascii=False), Image(data=raw, format="png"),
                    *(json.dumps(f) for f in files)]

        # Full-file delivery: the exact stored bytes as an MCP resource, never resized, never a
        # public link, file path or URL credential. Ownership is the same OAuth caller check.
        def image_file(image_id: str, part: str):
            import json
            if part == "report":
                report = image_guard(images().report, image_id=image_id, caller=_caller())
                return json.dumps(report, indent=2, ensure_ascii=False).encode(), "application/json", "report.json"
            metadata, raw = image_guard(images().result, image_id=image_id, caller=_caller())
            if raw is None:
                raise ToolError("No succeeded image for this caller yet; call get_image_result for its state.")
            return raw, "image/png", "image.png"

        def file_block(image_id: str, part: str) -> dict:
            import base64
            raw, mime, name = image_file(image_id, part)
            return {"relay_file": name, "image_id": image_id, "mime_type": mime, "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(), "encoding": "base64",
                    "data": base64.b64encode(raw).decode()}

        @mcp.tool
        def get_image_file(image_id: str, part: Annotated[Literal["png", "report"], Field(
                description="png: the original 1080x1350 PNG. report: the render report JSON.")] = "png") -> list:
            """The exact original file for your own succeeded image, as an embedded MCP resource (base64 blob).
            Not a resized preview. Save the resource bytes and compare their SHA-256 with sha256."""
            import base64
            import json
            from mcp import types
            from .images.jobs import image_uri
            raw, mime, name = image_file(image_id, part)
            uri = image_uri(image_id, name)
            summary = {"image_id": image_id, "part": part, "resource_uri": uri, "mime_type": mime, "bytes": len(raw),
                       "sha256": hashlib.sha256(raw).hexdigest(),
                       "verify": "decode the resource blob from base64, save it unchanged, then: shasum -a 256 <file>"}
            if part == "png":
                summary.update(width=1080, height=1350)
            blob = types.BlobResourceContents(uri=uri, mime_type=mime, blob=base64.b64encode(raw).decode())
            return [json.dumps(summary, ensure_ascii=False), types.EmbeddedResource(type="resource", resource=blob)]

        def resource_guard(image_id: str, part: str) -> bytes:
            from fastmcp.exceptions import ResourceError
            try:
                return image_file(image_id, part)[0]
            except ToolError:
                raise ResourceError("Image file unavailable; verify ownership and that the image succeeded.") from None

        @mcp.resource("relay://images/{image_id}/image.png", mime_type="image/png")
        def image_png(image_id: str) -> bytes:
            """Your succeeded image: the original PNG bytes."""
            return resource_guard(image_id, "png")

        @mcp.resource("relay://images/{image_id}/report.json", mime_type="application/json")
        def image_report(image_id: str) -> bytes:
            """Your succeeded image's render report."""
            return resource_guard(image_id, "report")

    return mcp
