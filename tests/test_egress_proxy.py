"""Provider-only egress proxy: real local sockets, no internet. The upstream is a loopback echo server
reached through an injected opener; name resolution is injected so public/private rules are tested."""
import asyncio
import json
import ssl

import pytest

from metricer_relay.workers import egress_proxy as ep

PUBLIC = {"chatgpt.com": ["104.18.32.47"], "api.anthropic.com": ["160.79.104.10"], "example.com": ["104.20.23.154"],
          "rebind.example.org": ["10.0.0.5"], "mixed.example.org": ["104.20.23.154", "127.0.0.1"],
          "metadata.example.org": ["169.254.169.254"]}


@pytest.fixture
async def stack():
    async def echo(r, w):
        while data := await r.read(65536):
            w.write(b"echo:" + data)
            await w.drain()
        w.close()
    upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
    up_port = upstream.sockets[0].getsockname()[1]
    opened, logs = [], []

    async def resolver(host, port):
        if host not in PUBLIC:
            raise OSError("NXDOMAIN")
        return PUBLIC[host]

    async def opener(addr, port):
        opened.append((addr, port))
        return await asyncio.open_connection("127.0.0.1", up_port)

    servers = []

    async def make(mode, allow="chatgpt.com,auth.openai.com"):
        p = ep.Proxy(mode, ep.parse_allow(allow), "codex", resolver=resolver, log=logs.append, opener=opener)
        s = await p.serve("127.0.0.1", 0)
        servers.append(s)
        return s.sockets[0].getsockname()[1]

    yield {"make": make, "opened": opened, "logs": logs}
    for s in servers:
        s.close()
    upstream.close()


def hello(name: str | None) -> bytes:
    """A real ClientHello from Python's TLS stack (SNI = name; None sends no SNI)."""
    ctx = ssl.create_default_context()
    if name is None:
        ctx.check_hostname = False
    obj = ctx.wrap_bio(ssl.MemoryBIO(), out := ssl.MemoryBIO(), server_hostname=name)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return out.read()


async def connect(port, request: bytes):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(request)
    await w.drain()
    status = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    return r, w, status.split(b" ")[1].decode()


async def test_enforce_tunnels_allowlisted_host_end_to_end(stack):
    port = await stack["make"]("enforce")
    r, w, code = await connect(port, b"CONNECT chatgpt.com:443 HTTP/1.1\r\nHost: chatgpt.com:443\r\n\r\n")
    assert code == "200"
    ch = hello("chatgpt.com")
    w.write(ch)
    await w.drain()
    assert await asyncio.wait_for(r.readexactly(5 + len(ch)), 5) == b"echo:" + ch
    w.write(b"more")
    await w.drain()
    assert await asyncio.wait_for(r.read(100), 5) == b"echo:more"
    w.close()
    await asyncio.sleep(0.05)
    assert stack["opened"] == [("104.18.32.47", 443)]
    rec = stack["logs"][-1]
    assert rec["decision"] == "allowed" and rec["host"] == "chatgpt.com" and rec["bytes_up"] == len(ch) + 4
    assert "more" not in json.dumps(rec)  # no payload in logs


@pytest.mark.parametrize("mode", ["enforce", "log"])
@pytest.mark.parametrize("first_bytes", [
    hello("evil.example.com"),        # shared-CDN bypass: CONNECT the provider, TLS to another site
    hello("chatgpt.com.evil.io"),
    hello(None),                      # no SNI at all
    b"GET / HTTP/1.1\r\nHost: chatgpt.com\r\n\r\n",   # plaintext through the tunnel
    b"",                              # nothing, then close
])
async def test_tunnel_needs_a_client_hello_naming_the_connect_host(stack, mode, first_bytes):
    port = await stack["make"](mode)
    r, w, code = await connect(port, b"CONNECT chatgpt.com:443 HTTP/1.1\r\n\r\n")
    assert code == "200"
    w.write(first_bytes)
    await w.drain()
    if not first_bytes:
        w.write_eof()
    assert await asyncio.wait_for(r.read(100), 5) == b""  # closed; nothing echoed back
    w.close()
    await asyncio.sleep(0.05)
    assert stack["opened"] == []  # upstream never contacted
    assert "SNI" in stack["logs"][-1]["reason"]


def test_sni_parser_reads_real_hellos_and_rejects_junk():
    assert ep.client_hello_sni(hello("api.anthropic.com")) == "api.anthropic.com"
    assert ep.client_hello_sni(hello("ChatGPT.com")) == "chatgpt.com"
    assert ep.client_hello_sni(hello(None)) is None
    ch = hello("chatgpt.com")
    for junk in (b"", b"\x16\x03\x01", ch[:40], b"\x17" + ch[1:], b"\x16\x03\x01\x00\x05\x02\x00\x00\x01\x00"):
        assert ep.client_hello_sni(junk) is None


@pytest.mark.parametrize("request_line,code,reason", [
    (b"CONNECT example.com:443 HTTP/1.1", "403", "allowlist"),
    (b"CONNECT api.anthropic.com:443 HTTP/1.1", "403", "allowlist"),       # the other family's provider
    (b"CONNECT chatgpt.com:80 HTTP/1.1", "403", "only port 443"),
    (b"CONNECT chatgpt.com:22 HTTP/1.1", "403", "only port 443"),
    (b"CONNECT 104.18.32.47:443 HTTP/1.1", "403", "IP literals"),
    (b"CONNECT [2606:4700::6812:202f]:443 HTTP/1.1", "403", "IP literals"),
    (b"GET http://chatgpt.com/ HTTP/1.1", "405", "only CONNECT"),
    (b"CONNECT chatgpt.com.evil.example:443 HTTP/1.1", "403", "allowlist"),
    (b"CONNECT evilchatgpt.com:443 HTTP/1.1", "403", "allowlist"),
])
async def test_enforce_refuses_everything_else(stack, request_line, code, reason):
    port = await stack["make"]("enforce")
    _, w, got = await connect(port, request_line + b"\r\n\r\n")
    w.close()
    await asyncio.sleep(0.05)
    assert got == code and reason in stack["logs"][-1]["reason"] and stack["opened"] == []


@pytest.mark.parametrize("host", ["rebind.example.org", "mixed.example.org", "metadata.example.org"])
async def test_names_resolving_to_private_addresses_are_refused_in_both_modes(stack, host):
    for mode, allow in (("enforce", host), ("log", "")):
        port = await stack["make"](mode, allow)
        _, w, code = await connect(port, f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
        w.close()
        assert code == "403"
    await asyncio.sleep(0.05)
    assert stack["opened"] == [] and all("non-public" in x["reason"] for x in stack["logs"])


async def test_log_mode_allows_but_records_what_enforce_would_deny(stack):
    port = await stack["make"]("log")
    for host in ("chatgpt.com", "example.com"):
        r, w, code = await connect(port, f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
        assert code == "200"
        w.write(hello(host))
        await w.drain()
        await asyncio.wait_for(r.read(10), 5)
        w.close()
    _, w, code = await connect(port, b"CONNECT 1.1.1.1:443 HTTP/1.1\r\n\r\n")  # IP literal: still refused
    w.close()
    await asyncio.sleep(0.05)
    assert code == "403"
    decisions = {x.get("host"): x["decision"] for x in stack["logs"]}
    assert decisions["chatgpt.com"] == "allowed"
    assert decisions["example.com"] == "allowed (log mode: enforce would deny)"


async def test_unresolvable_and_oversized_requests(stack):
    port = await stack["make"]("log")
    _, w, code = await connect(port, b"CONNECT nowhere.example.net:443 HTTP/1.1\r\n\r\n")
    w.close()
    assert code == "502"
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(b"CONNECT chatgpt.com:443 HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n")
    await w.drain()
    reply = await asyncio.wait_for(r.read(200), 5)
    w.close()
    assert reply.startswith(b"HTTP/1.1 400")


def test_configuration_is_strict():
    assert ep.parse_allow(" chatgpt.com, *.anthropic.com ,") == ("chatgpt.com", "*.anthropic.com")
    assert ep.allowed("api.anthropic.com", ("*.anthropic.com",)) and not ep.allowed("anthropic.com.evil.io", ("*.anthropic.com",))
    for bad in ("http://chatgpt.com", "chatgpt.com/path", "*", "1.2.3.4", "chat gpt.com"):
        with pytest.raises(ValueError):
            ep.parse_allow(bad)
    with pytest.raises(ValueError, match="non-empty"):
        ep.Proxy("enforce", ())
    with pytest.raises(ValueError, match="log or enforce"):
        ep.Proxy("off", ("chatgpt.com",))
