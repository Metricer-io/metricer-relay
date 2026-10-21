"""The real FastMCP client against the server: in-memory, and loopback HTTP with bearer auth."""

import asyncio
import socket

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay.server import build_server, new_token_line
from metricer_relay.service import TaskService
from conftest import FACTS, INSTR

EXPECTED_TOOLS = {"submit_task", "inspect_context", "start_job", "get_status", "get_result", "get_full_draft",
                  "get_build_file", "cancel_job"}


async def full_flow(client: Client, key: str = "mcp-flow-0001") -> dict:
    sub = (await client.call_tool("submit_task", {
        "relay_opt_in": True, "role_id": "russell", "objective": "Proposed test brief: demo-booking funnel outline.",
        "context_ids": [INSTR, FACTS], "output_contract": "russell_strategy_v1", "idempotency_key": key,
    })).data
    insp = (await client.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
    assert insp["ready"]
    job = (await client.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})).data
    for _ in range(100):
        st = (await client.call_tool("get_status", {"job_id": job["job_id"]})).data
        if st["state"] not in ("starting", "running"):
            break
        await asyncio.sleep(0.1)
    return (await client.call_tool("get_result", {"job_id": job["job_id"]})).data


async def test_in_memory_client_full_flow(make_cfg):
    cfg = make_cfg()
    mcp = build_server(cfg)
    async with Client(mcp) as client:
        tools = {t.name for t in await client.list_tools()}
        assert tools == EXPECTED_TOOLS
        res = await full_flow(client)
        assert res["state"] == "succeeded"
        assert res["summary"]["review_notice"].startswith("DRAFT")
        with pytest.raises(ToolError, match="relay_opt_in"):
            await client.call_tool("submit_task", {
                "relay_opt_in": False, "role_id": "russell", "objective": "x", "context_ids": [INSTR],
                "output_contract": "russell_strategy_v1", "idempotency_key": "mcp-flow-0002"})
        with pytest.raises(ToolError, match="unknown task_id"):
            await client.call_tool("inspect_context", {"task_id": "task_nope"})


async def test_no_tool_accepts_paths_commands_or_executables(make_cfg):
    async with Client(build_server(make_cfg())) as client:
        for t in await client.list_tools():
            props = set(t.input_schema.get("properties", {}))
            assert not props & {"path", "file", "command", "cmd", "argv", "args", "executable", "env", "shell", "cwd"}


async def test_internal_errors_are_masked(make_cfg, monkeypatch):
    svc = TaskService(make_cfg())
    try:
        def boom(*a, **k):
            raise RuntimeError("internal detail /Users/secret/path sk-123")

        monkeypatch.setattr(svc, "get_status", boom)
        async with Client(build_server(svc.cfg, service=svc)) as client:
            with pytest.raises(ToolError) as e:
                await client.call_tool("get_status", {"job_id": "job_x"})
            assert "sk-123" not in str(e.value) and "/Users/secret" not in str(e.value)
    finally:
        await svc.aclose()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_http_requires_bearer_token(make_cfg, tmp_path):
    token, line = new_token_line("grokbot-test")
    tf = tmp_path / "tokens.txt"
    tf.write_text(line + "\n")
    port = _free_port()
    cfg = make_cfg(token_file=tf, http_port=port)
    mcp = build_server(cfg, http_auth=True)
    app = mcp.http_app(path="/mcp")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        url = f"http://127.0.0.1:{port}/mcp"
        async with httpx2.AsyncClient() as h:
            r = await h.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                             headers={"Accept": "application/json, text/event-stream"})
            assert r.status_code == 401
            r = await h.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                             headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer wrong-token"})
            assert r.status_code == 401
        async with Client(url, auth=token) as client:
            assert {t.name for t in await client.list_tools()} == EXPECTED_TOOLS
            res = await full_flow(client, key="http-flow-0001")
            assert res["state"] == "succeeded"
        assert token not in (tmp_path / "tokens.txt").read_text()
    finally:
        server.should_exit = True
        await task


def test_http_refuses_non_loopback_and_missing_tokens(make_cfg):
    from metricer_relay.config import ConfigError

    with pytest.raises(ConfigError, match="loopback"):
        make_cfg(http_host="0.0.0.0")
    with pytest.raises(ValueError, match="token_file"):
        build_server(make_cfg(), http_auth=True)


async def test_image_file_is_the_exact_owner_scoped_original_as_a_resource(make_cfg, monkeypatch):
    """Full-file delivery: embedded blob and resource read return the stored bytes, never a preview."""
    import base64
    import hashlib
    import json
    from pathlib import Path
    from metricer_relay.images import jobs
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 400
    mine = "task_" + "a" * 20

    class Images:
        def __init__(self, *a):
            pass

        def result(self, *, image_id, caller):
            if image_id != mine or caller != "local-operator":
                raise ValueError("unknown image request for this caller")
            return {"image_id": image_id, "state": "succeeded"}, png

        def report(self, *, image_id, caller):
            self.result(image_id=image_id, caller=caller)
            return {"report_version": "synthetic", "image": {"sha256": hashlib.sha256(png).hexdigest()}}

    monkeypatch.setattr(jobs, "ImageJobs", Images)
    cfg = make_cfg()
    object.__setattr__(cfg, "image_policy", Path("/synthetic/image-policy.json"))  # tools only; Images is faked
    async with Client(build_server(cfg)) as client:
        res = await client.call_tool("get_image_file", {"image_id": mine})
        summary, embedded = json.loads(res.content[0].text), res.content[1].resource
        raw = base64.b64decode(embedded.blob)
        assert raw == png and summary["sha256"] == hashlib.sha256(png).hexdigest() and summary["bytes"] == len(png)
        assert embedded.mime_type == "image/png" and str(embedded.uri) == f"relay://images/{mine}/image.png"
        report = await client.call_tool("get_image_file", {"image_id": mine, "part": "report"})
        assert json.loads(base64.b64decode(report.content[1].resource.blob))["image"]["sha256"] == summary["sha256"]
        read = await client.read_resource(f"relay://images/{mine}/image.png")
        assert base64.b64decode(read[0].blob) == png
        result = await client.call_tool("get_image_result", {"image_id": mine})
        meta = json.loads(result.content[0].text)
        assert {"image_id": mine, "state": "succeeded"}.items() <= meta.items()
        assert result.content[1].type == "image" and base64.b64decode(result.content[1].data) == png
        files = {f["relay_file"]: f for f in (json.loads(b.text) for b in result.content[2:])}
        assert set(files) == {"image.png", "report.json"} and meta["download"]["files"][0]["relay_file"] == "image.png"
        saved = base64.b64decode(files["image.png"]["data"])
        assert saved == png and files["image.png"]["sha256"] == summary["sha256"] == meta["download"]["files"][0]["sha256"]
        assert base64.b64decode(files["report.json"]["data"]) == base64.b64decode(report.content[1].resource.blob)
        other = "task_" + "b" * 20
        with pytest.raises(ToolError, match="Image request refused"):
            await client.call_tool("get_image_file", {"image_id": other})
        with pytest.raises(ToolError, match="Image request refused"):
            await client.call_tool("get_image_result", {"image_id": other})
        with pytest.raises(Exception, match="unavailable"):
            await client.read_resource(f"relay://images/{other}/image.png")
        with pytest.raises(Exception):
            await client.read_resource("relay://images/../../etc/passwd/image.png")


async def test_discovery_trace_logs_only_sanitized_tools_list_fields(make_cfg, tmp_path, monkeypatch, capsys):
    import json
    import time
    from metricer_relay import discovery_log
    token, line = new_token_line("trace-probe")
    tf = tmp_path / "tokens.txt"
    tf.write_text(line + "\n")
    monkeypatch.setenv(discovery_log.ENV, "x")  # malformed: off
    assert discovery_log.window({discovery_log.ENV: "x"}) is None
    assert discovery_log.window({discovery_log.ENV: str(time.time() + 49 * 3600)}) is None  # over 48 h: off
    assert discovery_log.window({discovery_log.ENV: str(time.time() - 1)}) is None  # expired: off
    monkeypatch.setenv(discovery_log.ENV, str(time.time() + 600))
    port = _free_port()
    mcp = build_server(make_cfg(token_file=tf, http_port=port), http_auth=True)
    server = uvicorn.Server(uvicorn.Config(mcp.http_app(path="/mcp"), host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    secret = "argument-value-never-logged"
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        async with Client(f"http://127.0.0.1:{port}/mcp", auth=token) as client:
            listed = sorted(t.name for t in await client.list_tools())
            with pytest.raises(ToolError):
                await client.call_tool("inspect_context", {"task_id": secret})
    finally:
        server.should_exit = True
        await task
    err = capsys.readouterr().err
    records = [json.loads(l) for l in err.splitlines() if '"relay.discovery.tools_list"' in l]
    # Two genuine tools/list requests: the explicit one, and the one FastMCP's client sends before tools/call.
    assert len(records) == 2
    r = records[0]
    assert records[1]["tools"] == r["tools"]
    assert set(r) == {"event", "at", "client_id", "scopes", "path", "tool_count", "tools"}
    assert r["client_id"] == "trace-probe" and r["scopes"] == ["relay"] and r["path"] == "/mcp"
    assert r["tools"] == listed and r["tool_count"] == len(listed)
    for leaked in (token, secret, "Bearer", "authorization", "Authorization"):
        assert leaked not in err
