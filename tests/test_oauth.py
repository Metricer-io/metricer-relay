"""OAuth on the HTTP endpoint, over real loopback HTTP: discovery, registration (grants nothing),
owner sign-in on the consent page, PKCE, token expiry/refresh/revocation, and task ownership."""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay.config import ConfigError, OAuthSettings, load_config
from metricer_relay.oauth import new_owner_record, totp_at
from metricer_relay.server import build_server, new_token_line
from conftest import FACTS, INSTR

PASS = "correct horse battery staple"
CB = "http://127.0.0.1:9/callback"  # loopback test callback; never contacted (redirects are not followed)
ACCEPT = {"Accept": "application/json, text/event-stream"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def owner(tmp_path):
    rec, secret = new_owner_record(PASS)
    p = tmp_path / "owner.json"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    return p, secret


class Relay:
    def __init__(self, base, mcp, secret, static_token):
        self.base, self.mcp, self.secret, self.static_token = base, mcp, secret, static_token
        self.provider = mcp.auth

    def totp(self) -> str:
        """The current code. Each code works once, so tests that sign in repeatedly forget used codes;
        replay protection itself is tested with explicit codes."""
        self.provider.store.x("DELETE FROM totp_used")
        return totp_at(self.secret, int(self.provider._now()) // 30)


@asynccontextmanager
async def running(make_cfg, tmp_path, owner, **oauth_kw):
    owner_file, secret = owner
    port = _free_port()
    token, line = new_token_line("operator-probe")
    tf = tmp_path / "tokens.txt"
    tf.write_text(line + "\n")
    settings = OAuthSettings(base_url=f"http://127.0.0.1:{port}", owner_file=owner_file,
                             allow_loopback_redirects=True, **oauth_kw)
    cfg = make_cfg(http_port=port, token_file=tf, oauth=settings)
    mcp = build_server(cfg, http_auth=True)
    server = uvicorn.Server(uvicorn.Config(mcp.http_app(path="/mcp"), host="127.0.0.1", port=port,
                                           log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        yield Relay(f"http://127.0.0.1:{port}", mcp, secret, token)
    finally:
        server.should_exit = True
        await task


def pkce() -> tuple[str, str]:
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().rstrip("=")


async def register(h, base, redirect=CB, **kw) -> httpx2.Response:
    body = {"client_name": kw.pop("name", "Grokbot test"), "redirect_uris": [redirect],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none", **kw}
    return await h.post(base + "/register", json=body)


async def start_authorize(h, r: Relay, client_id, challenge, state="st-1", **extra) -> httpx2.Response:
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": CB, "code_challenge": challenge,
         "code_challenge_method": "S256", "state": state, "scope": "relay", "resource": r.base + "/mcp", **extra}
    return await h.get(r.base + "/authorize", params=q)


def req_of(location: str) -> str:
    return parse_qs(urlparse(location).query)["req"][0]


async def consent(h, r: Relay, req, action="approve", passphrase=PASS, code=None) -> httpx2.Response:
    return await h.post(r.base + "/oauth/consent",
                        data={"req": req, "action": action, "passphrase": passphrase,
                              "totp": code if code is not None else r.totp()})


async def token(h, r: Relay, **form) -> httpx2.Response:
    return await h.post(r.base + "/token", data=form)


async def full_grant(h, r: Relay, client_id) -> dict:
    v, c = pkce()
    a = await start_authorize(h, r, client_id, c)
    resp = await consent(h, r, req_of(a.headers["location"]))
    assert resp.status_code == 303, resp.text
    code = parse_qs(urlparse(resp.headers["location"]).query)["code"][0]
    t = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=client_id, code_verifier=v)
    assert t.status_code == 200, t.text
    return t.json()


async def mcp_status(h, r: Relay, access) -> int:
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    resp = await h.post(r.base + "/mcp", json=init, headers={**ACCEPT, "Authorization": f"Bearer {access}"})
    return resp.status_code


SUBMIT = {"relay_opt_in": True, "role_id": "russell", "objective": "Proposed test brief: demo-booking funnel outline.",
          "context_ids": [INSTR, FACTS], "output_contract": "russell_strategy_v1"}


# ---- discovery ---------------------------------------------------------------------------------

async def test_discovery(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        resp = await h.post(r.base + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=ACCEPT)
        assert resp.status_code == 401
        assert "resource_metadata=" in resp.headers["www-authenticate"]
        prm = (await h.get(r.base + "/.well-known/oauth-protected-resource/mcp")).json()
        assert prm["resource"].rstrip("/") == r.base + "/mcp"
        assert [s.rstrip("/") for s in prm["authorization_servers"]] == [r.base]
        md = (await h.get(r.base + "/.well-known/oauth-authorization-server")).json()
        assert md["issuer"].rstrip("/") == r.base
        for k, path in (("authorization_endpoint", "/authorize"), ("token_endpoint", "/token"),
                        ("registration_endpoint", "/register"), ("revocation_endpoint", "/revoke")):
            assert md[k] == r.base + path
        assert md["code_challenge_methods_supported"] == ["S256"]
        assert md["scopes_supported"] == ["relay"]
        assert set(md["grant_types_supported"]) >= {"authorization_code", "refresh_token"}


# ---- registration grants nothing ---------------------------------------------------------------

async def test_registration_alone_grants_nothing(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        reg = await register(h, r.base)
        assert reg.status_code == 201, reg.text
        cid = reg.json()["client_id"]
        assert "access_token" not in reg.json()
        # Guessing a code or using the registration response as a token gets nothing.
        t = await token(h, r, grant_type="authorization_code", code="guess", redirect_uri=CB, client_id=cid,
                        code_verifier="x" * 50)
        assert t.status_code in (400, 401) and t.json()["error"] == "invalid_grant"
        assert await mcp_status(h, r, cid) == 401
        # Authorizing lands on the owner sign-in page, never straight back with a code.
        _, c = pkce()
        a = await start_authorize(h, r, cid, c)
        assert a.status_code == 302 and a.headers["location"].startswith(r.base + "/oauth/consent?req=")
        page = await h.get(a.headers["location"])
        assert page.status_code == 200 and "Owner passphrase" in page.text and cid in page.text
        assert "code=" not in a.headers["location"]
        assert r.provider.store.q("SELECT COUNT(*) FROM tokens")[0][0] == 0
        assert r.provider.store.q("SELECT COUNT(*) FROM codes")[0][0] == 0


async def test_registration_restrictions(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        for bad in ("https://evil.example/callback", "http://evil.example/cb", "https://grok.com.evil.example/connectors/oauth/callback"):
            resp = await register(h, r.base, redirect=bad)
            assert resp.status_code == 400 and resp.json()["error"] == "invalid_redirect_uri", bad
        resp = await register(h, r.base, redirect="https://grok.com/connectors/oauth/callback")
        assert resp.status_code == 201
        resp = await register(h, r.base, grant_types=["authorization_code", "client_credentials"])
        assert resp.status_code == 400
        # registration rate limit (10/hour)
        codes = [(await register(h, r.base, name=f"c{i}")).status_code for i in range(12)]
        assert codes.count(201) == 9 and codes[-1] == 400  # one already registered above


async def test_production_settings_refuse_loopback_callbacks(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        r.provider.settings = replace(r.provider.settings, allow_loopback_redirects=False)
        assert (await register(h, r.base)).status_code == 400
        for uri in ("https://grok.com/connectors-oauth-exchange-code/", "https://www.cursor.com/agents/mcp/oauth/callback"):
            assert (await register(h, r.base, redirect=uri)).status_code == 201


# ---- owner sign-in -----------------------------------------------------------------------------

async def test_consent_requires_owner_passphrase_and_totp(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        _, c = pkce()
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        resp = await consent(h, r, req, passphrase="wrong passphrase!!")
        assert resp.status_code == 403 and "location" not in resp.headers
        cur = {totp_at(r.secret, int(r.provider._now()) // 30 + d) for d in (-1, 0, 1)}
        resp = await consent(h, r, req, code=next(c for c in ("000000", "111111", "222222", "333333") if c not in cur))
        assert resp.status_code == 403
        # third wrong attempt spends the request
        resp = await consent(h, r, req, passphrase="")
        assert resp.status_code == 403 and "Start the connection again" in resp.text
        assert (await consent(h, r, req)).status_code == 400
        assert r.provider.store.q("SELECT COUNT(*) FROM codes")[0][0] == 0


async def test_consent_page_headers_and_deny(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base, name="<script>x</script>")).json()["client_id"]
        _, c = pkce()
        loc = (await start_authorize(h, r, cid, c, state="s-deny")).headers["location"]
        page = await h.get(loc)
        csp = page.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "form-action 'self' http://127.0.0.1:9" in csp
        assert page.headers["cache-control"] == "no-store" and "<script>x" not in page.text
        resp = await consent(h, r, req_of(loc), action="deny", passphrase="", code="")
        assert resp.status_code == 303
        q = parse_qs(urlparse(resp.headers["location"]).query)
        assert q["error"] == ["access_denied"] and q["state"] == ["s-deny"] and "code" not in q
        assert (await h.get(loc)).status_code == 400  # request is gone


async def test_cursor_callback_csp_allows_redirect_chain(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cb = "https://www.cursor.com/agents/mcp/oauth/callback"
        cid = (await register(h, r.base, redirect=cb)).json()["client_id"]
        _, c = pkce()
        loc = (await start_authorize(h, r, cid, c, redirect_uri=cb)).headers["location"]
        csp = (await h.get(loc)).headers["content-security-policy"]
        assert "form-action 'self' https://www.cursor.com https://cursor.com http://localhost:8787;" in csp


async def test_totp_codes_work_once_and_lockout(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        now_code = totp_at(r.secret, int(r.provider._now()) // 30)
        _, c = pkce()
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        assert (await consent(h, r, req, code=now_code)).status_code == 303
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        assert (await consent(h, r, req, code=now_code)).status_code == 403  # replay of a used code
        # 5 failures (across requests) lock sign-in, even with correct credentials
        for _ in range(4):
            req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
            assert (await consent(h, r, req, passphrase="nope nope nope")).status_code == 403
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        resp = await consent(h, r, req)
        assert resp.status_code == 429 and "location" not in resp.headers
        real = r.provider._now
        r.provider._now = lambda: real() + 901
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        assert (await consent(h, r, req)).status_code == 303


async def test_authorize_rejects_unknown_client_and_wrong_resource(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        _, c = pkce()
        a = await start_authorize(h, r, "not-registered", c)
        assert a.status_code == 400
        cid = (await register(h, r.base)).json()["client_id"]
        a = await start_authorize(h, r, cid, c, resource="https://other.example/mcp")
        assert a.status_code == 302 and "error=invalid_request" in a.headers["location"]
        a = await start_authorize(h, r, cid, c, redirect_uri="http://127.0.0.1:9/other")
        assert a.status_code == 400  # not this client's registered callback
        a = await start_authorize(h, r, cid, c, code_challenge_method="plain")
        assert "consent" not in a.headers.get("location", "")


# ---- codes and tokens --------------------------------------------------------------------------

async def test_pkce_and_code_single_use(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        other = (await register(h, r.base, name="other")).json()["client_id"]
        v, c = pkce()
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        code = parse_qs(urlparse((await consent(h, r, req)).headers["location"]).query)["code"][0]
        bad = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=cid, code_verifier="y" * 50)
        assert bad.json()["error"] == "invalid_grant"
        stolen = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=other, code_verifier=v)
        assert stolen.json()["error"] == "invalid_grant"
        ok = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=cid, code_verifier=v)
        assert ok.status_code == 200 and ok.json()["token_type"].lower() == "bearer" and ok.json()["expires_in"] == 3600
        assert await mcp_status(h, r, ok.json()["access_token"]) == 200
        # replaying the code fails and revokes what it produced
        again = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=cid, code_verifier=v)
        assert again.json()["error"] == "invalid_grant"
        assert await mcp_status(h, r, ok.json()["access_token"]) == 401
        # nothing secret is stored in clear
        dump = "\n".join(str(row) for t in ("codes", "tokens") for row in r.provider.store.q(f"SELECT * FROM {t}"))
        assert code not in dump and ok.json()["access_token"] not in dump and ok.json()["refresh_token"] not in dump


async def test_code_expiry(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        v, c = pkce()
        req = req_of((await start_authorize(h, r, cid, c)).headers["location"])
        code = parse_qs(urlparse((await consent(h, r, req)).headers["location"]).query)["code"][0]
        r.provider.store.x("UPDATE codes SET expires = expires - 301")
        resp = await token(h, r, grant_type="authorization_code", code=code, redirect_uri=CB, client_id=cid, code_verifier=v)
        assert resp.json()["error"] == "invalid_grant"


async def test_access_expiry_refresh_rotation_and_reuse(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        t1 = await full_grant(h, r, cid)
        assert await mcp_status(h, r, t1["access_token"]) == 200
        real = r.provider._now
        r.provider._now = lambda: real() + 3601  # past the 1-hour access lifetime
        assert await mcp_status(h, r, t1["access_token"]) == 401
        t2 = (await token(h, r, grant_type="refresh_token", refresh_token=t1["refresh_token"], client_id=cid)).json()
        assert t2["refresh_token"] != t1["refresh_token"]
        assert await mcp_status(h, r, t2["access_token"]) == 200
        # reusing the rotated refresh token revokes the whole family
        reuse = await token(h, r, grant_type="refresh_token", refresh_token=t1["refresh_token"], client_id=cid)
        assert reuse.json()["error"] == "invalid_grant"
        assert await mcp_status(h, r, t2["access_token"]) == 401
        dead = await token(h, r, grant_type="refresh_token", refresh_token=t2["refresh_token"], client_id=cid)
        assert dead.json()["error"] == "invalid_grant"
        # refresh tokens expire too
        t3 = await full_grant(h, r, cid)
        r.provider._now = lambda: real() + 3601 + 30 * 86400 + 1
        old = await token(h, r, grant_type="refresh_token", refresh_token=t3["refresh_token"], client_id=cid)
        assert old.json()["error"] == "invalid_grant"


async def test_revocation(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        cid = (await register(h, r.base)).json()["client_id"]
        other = (await register(h, r.base, name="other")).json()["client_id"]
        t = await full_grant(h, r, cid)
        # The SDK's revocation request model requires a client_secret field even for public clients
        # (an empty one is accepted); without it the request is refused and nothing is revoked.
        resp = await h.post(r.base + "/revoke", data={"token": t["access_token"], "client_id": cid})
        assert resp.status_code == 400 and await mcp_status(h, r, t["access_token"]) == 200
        # another client cannot revoke this client's token
        assert (await h.post(r.base + "/revoke", data={"token": t["access_token"], "client_id": other, "client_secret": ""})).status_code == 200
        assert await mcp_status(h, r, t["access_token"]) == 200
        assert (await h.post(r.base + "/revoke", data={"token": t["access_token"], "client_id": cid, "client_secret": ""})).status_code == 200
        assert await mcp_status(h, r, t["access_token"]) == 401
        resp = await token(h, r, grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid)
        assert resp.json()["error"] == "invalid_grant"
        # revoking by refresh token ends the access token too
        t = await full_grant(h, r, cid)
        await h.post(r.base + "/revoke", data={"token": t["refresh_token"], "token_type_hint": "refresh_token", "client_id": cid, "client_secret": ""})
        assert await mcp_status(h, r, t["access_token"]) == 401
        # operator CLI path: removing a client kills its tokens
        t = await full_grant(h, r, cid)
        assert r.provider.store.revoke_client(cid) >= 2
        assert await mcp_status(h, r, t["access_token"]) == 401
        assert (await start_authorize(h, r, cid, pkce()[1])).status_code == 400


# ---- task ownership ----------------------------------------------------------------------------

async def test_task_ownership_across_oauth_clients_and_operator_tokens(make_cfg, tmp_path, owner):
    async with running(make_cfg, tmp_path, owner) as r, httpx2.AsyncClient() as h:
        a = (await register(h, r.base, name="Grokbot")).json()["client_id"]
        b = (await register(h, r.base, name="Other")).json()["client_id"]
        ta, tb = await full_grant(h, r, a), await full_grant(h, r, b)
        url = r.base + "/mcp"
        async with Client(url, auth=ta["access_token"]) as ca:
            sub = (await ca.call_tool("submit_task", {**SUBMIT, "idempotency_key": "oauth-own-0001"})).data
            insp = (await ca.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
            assert insp["manifest"]["worker_backend"].startswith("fake")
            job = (await ca.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})).data
            for _ in range(100):
                st = (await ca.call_tool("get_status", {"job_id": job["job_id"]})).data
                if st["state"] not in ("starting", "running", "cancelling"):
                    break
                await asyncio.sleep(0.1)
            assert (await ca.call_tool("get_result", {"job_id": job["job_id"]})).data["state"] == "succeeded"
        calls = (("inspect_context", {"task_id": sub["task_id"]}),
                 ("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]}),
                 ("get_status", {"job_id": job["job_id"]}), ("get_result", {"job_id": job["job_id"]}),
                 ("cancel_job", {"job_id": job["job_id"]}))
        for tok in (tb["access_token"], r.static_token):
            async with Client(url, auth=tok) as other:
                for tool, args in calls:
                    with pytest.raises(ToolError, match="unknown"):
                        await other.call_tool(tool, args)
                # same idempotency key from another caller makes a separate task
                sub2 = (await other.call_tool("submit_task", {**SUBMIT, "idempotency_key": "oauth-own-0001"})).data
                assert sub2["task_id"] != sub["task_id"]
        with sqlite3.connect(tmp_path / "data" / "relay.sqlite3") as db:
            owners = {row[0] for row in db.execute("SELECT caller FROM tasks")}
        assert owners == {"oauth:" + a, "oauth:" + b, "operator-probe"}


# ---- configuration guards ----------------------------------------------------------------------

def _write(tmp_path, ctx_root, extra: str, worker="fake") -> object:
    p = tmp_path / "relay.toml"
    p.write_text(f'[relay]\ndata_dir = "{tmp_path}/d"\ncontext_root = "{ctx_root}"\nworker = "{worker}"\n'
                 f'[codex]\nbin = "/bin/echo"\nhome = "{tmp_path}/ch"\n{extra}')
    return p


def test_config_guards(tmp_path, ctx_root, owner):
    of = owner[0]
    ok = f'[oauth]\nenabled = true\nbase_url = "https://relay.metricer.io"\nowner_file = "{of}"\n'
    cfg = load_config(_write(tmp_path, ctx_root, ok))
    assert cfg.oauth.base_url == "https://relay.metricer.io" and cfg.oauth.allow_loopback_redirects is False
    assert cfg.oauth.redirect_uris[0].startswith("https://grok.com/")
    with pytest.raises(ConfigError, match="fake"):
        load_config(_write(tmp_path, ctx_root, ok, worker="codex"))
    with pytest.raises(ConfigError, match="fake"):
        load_config(_write(tmp_path, ctx_root, ok + '[claude]\nbackend = "fake"\n'))
    for bad in ('"http://relay.metricer.io"', '"https://relay.metricer.io/mcp"'):
        with pytest.raises(ConfigError, match="base_url"):
            load_config(_write(tmp_path, ctx_root, ok.replace('"https://relay.metricer.io"', bad)))
    with pytest.raises(ConfigError, match="redirect_uris"):
        load_config(_write(tmp_path, ctx_root, ok + 'redirect_uris = ["http://evil.example/cb"]\n'))
    assert load_config(_write(tmp_path, ctx_root, ok.replace("true", "false"))).oauth is None


def test_owner_file_must_be_private(make_cfg, tmp_path, owner):
    of, _ = owner
    os.chmod(of, 0o644)
    cfg = make_cfg(oauth=OAuthSettings(base_url="http://127.0.0.1:1", owner_file=of))
    with pytest.raises(ValueError, match="chmod 600"):
        build_server(cfg, http_auth=True)


def test_totp_matches_rfc6238_vector():
    # RFC 6238 appendix B, SHA-1, T=59 -> 94287082 (8 digits); 6-digit form is the last six.
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp_at(secret, 59 // 30) == "287082"
