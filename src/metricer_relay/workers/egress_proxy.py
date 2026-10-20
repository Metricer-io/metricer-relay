"""Provider-only egress for real workers: a minimal HTTPS CONNECT proxy (standard library only).

Runs as its own container per worker family (relay-egress-codex, relay-egress-claude). Worker
containers sit on an internal Docker network with no route out; their only exit is this proxy via
HTTPS_PROXY. The proxy itself sits on the relay-worker bridge, so the host firewall still applies.

  EGRESS_MODE=log      allow every well-formed CONNECT, but log which ones `enforce` would deny
  EGRESS_MODE=enforce  allow only hostnames in EGRESS_ALLOW (exact names, or "*.example.com")
  EGRESS_ALLOW=chatgpt.com,auth.openai.com
  EGRESS_FAMILY=codex  (label for log lines only)

Always refused, in both modes: anything but CONNECT, ports other than 443, IP literals, names
that resolve to non-public addresses, and tunnels whose first bytes are not a TLS ClientHello whose
SNI is exactly the CONNECT host. The last rule closes the shared-CDN bypass (CONNECT chatgpt.com,
then a ClientHello naming another site on the same Cloudflare address): nothing reaches upstream
until the SNI matches. Encrypted ClientHello (outer SNI differs) is therefore refused too. What the
proxy still cannot see is the HTTP Host inside TLS; a CDN that serves a different Host than the SNI
(domain fronting) would be the remaining bypass, and Cloudflare rejects that mismatch. One JSON line per connection on stdout: host, port, decision,
byte counts. No payload, header or credential is ever logged; TLS stays end to end.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import sys
import time

PORT = 3128
MAX_HEADER = 8192
HEADER_TIMEOUT = 10.0
IDLE_TIMEOUT = 300.0
MAX_CONNECTIONS = 32
MAX_HELLO = 32768  # ClientHello bytes buffered for the SNI check (post-quantum key shares fit easily)
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def parse_allow(raw: str) -> tuple[str, ...]:
    out = []
    for item in (x.strip().lower() for x in raw.split(",")):
        if not item:
            continue
        name = item[2:] if item.startswith("*.") else item
        if not HOST_RE.fullmatch(name) or _is_ip(name):
            raise ValueError(f"bad allowlist entry {item!r} (host names only)")
        out.append(item)
    return tuple(out)


def allowed(host: str, allow: tuple[str, ...]) -> bool:
    return any(host == a or (a.startswith("*.") and host.endswith(a[1:])) for a in allow)


def parse_connect(head: bytes) -> tuple[str, int] | str:
    """Return (host, port) for a well-formed CONNECT, else a refusal reason."""
    try:
        line = head.split(b"\r\n", 1)[0].decode("ascii")
    except UnicodeDecodeError:
        return "non-ascii request line"
    parts = line.split(" ")
    if len(parts) != 3 or parts[0] != "CONNECT" or not parts[2].startswith("HTTP/1."):
        return "only CONNECT is supported"
    host, sep, port = parts[1].rpartition(":")
    if not sep or not port.isdigit():
        return "CONNECT target must be host:port"
    host = host.lower().rstrip(".")
    if host.startswith("[") or _is_ip(host):
        return "IP literals are not allowed"
    if not HOST_RE.fullmatch(host):
        return "invalid host name"
    return host, int(port)


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def client_hello_sni(data: bytes) -> str | None:
    """SNI host name from complete TLS records holding a ClientHello; None if absent or malformed."""
    hs, i = b"", 0
    while i + 5 <= len(data):
        if data[i] != 0x16 or data[i + 1] != 3:
            return None
        n = int.from_bytes(data[i + 3:i + 5], "big")
        hs += data[i + 5:i + 5 + n]
        i += 5 + n
    if len(hs) < 4 or hs[0] != 1:
        return None
    body = hs[4:4 + int.from_bytes(hs[1:4], "big")]
    try:
        j = 2 + 32
        j += 1 + body[j]                                      # session id
        j += 2 + int.from_bytes(body[j:j + 2], "big")         # cipher suites
        j += 1 + body[j]                                      # compression methods
        end = j + 2 + int.from_bytes(body[j:j + 2], "big")
        j += 2
        names = []
        while j + 4 <= end:
            typ, ln = int.from_bytes(body[j:j + 2], "big"), int.from_bytes(body[j + 2:j + 4], "big")
            ext = body[j + 4:j + 4 + ln]
            if typ == 0:
                k = 2
                while k + 3 <= len(ext):
                    nl = int.from_bytes(ext[k + 1:k + 3], "big")
                    if ext[k] == 0:
                        names.append(ext[k + 3:k + 3 + nl].decode("ascii").lower().rstrip("."))
                    k += 3 + nl
            j += 4 + ln
    except (IndexError, UnicodeDecodeError):
        return None
    return names[0] if len(names) == 1 else None


async def read_client_hello(reader: asyncio.StreamReader) -> bytes:
    """Read whole TLS records until the ClientHello handshake message is complete (bounded)."""
    data, hs = b"", b""
    while len(data) < MAX_HELLO:
        head = await reader.readexactly(5)
        if head[0] != 0x16:
            return data + head
        rec = await reader.readexactly(int.from_bytes(head[3:5], "big"))
        data += head + rec
        hs += rec
        if len(hs) >= 4 and len(hs) >= 4 + int.from_bytes(hs[1:4], "big"):
            return data
    return data


def public_only(addrs: list[str]) -> bool:
    return bool(addrs) and all(ipaddress.ip_address(a).is_global for a in addrs)


class Proxy:
    def __init__(self, mode: str, allow: tuple[str, ...], family: str = "", resolver=None, log=None, port_ok=(443,),
                 opener=None):
        if mode not in ("log", "enforce"):
            raise ValueError("EGRESS_MODE must be log or enforce")
        if mode == "enforce" and not allow:
            raise ValueError("enforce mode needs a non-empty EGRESS_ALLOW")
        self.mode, self.allow, self.family, self.port_ok = mode, allow, family, port_ok
        self.resolver = resolver or self._resolve
        self.opener = opener or asyncio.open_connection  # tests substitute a local upstream
        self.log = log or (lambda rec: print(json.dumps(rec), flush=True))
        self.slots = asyncio.Semaphore(MAX_CONNECTIONS)

    @staticmethod
    async def _resolve(host: str, port: int) -> list[str]:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return sorted({i[4][0] for i in infos})

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        rec = {"ts": round(time.time(), 3), "family": self.family, "mode": self.mode}
        try:
            async with self.slots:
                await self._handle(reader, writer, rec)
        except Exception as e:  # never crash the server on one connection
            rec.setdefault("decision", "error")
            rec["error"] = type(e).__name__
        finally:
            self.log(rec)
            writer.close()

    async def _handle(self, reader, writer, rec) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
        except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            return await self._refuse(writer, rec, 400, "bad or oversized request header")
        parsed = parse_connect(head)
        if isinstance(parsed, str):
            return await self._refuse(writer, rec, 405 if "CONNECT" in parsed else 403, parsed)
        host, port = parsed
        rec.update(host=host, port=port)
        if port not in self.port_ok:
            return await self._refuse(writer, rec, 403, "only port 443")
        listed = allowed(host, self.allow)
        rec["allowlisted"] = listed
        if not listed and self.mode == "enforce":
            return await self._refuse(writer, rec, 403, "host not on the allowlist")
        try:
            addrs = await asyncio.wait_for(self.resolver(host, port), HEADER_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            return await self._refuse(writer, rec, 502, "name did not resolve")
        if not public_only(addrs):
            return await self._refuse(writer, rec, 403, "resolves to a non-public address")
        # Answer 200, then hold the client's first bytes: nothing goes upstream unless they are a
        # ClientHello naming exactly this host.
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        try:
            hello = await asyncio.wait_for(read_client_hello(reader), HEADER_TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            hello = b""
        sni = client_hello_sni(hello)
        if sni != host:
            rec.update(decision="refused", reason="TLS SNI missing or different from the CONNECT host",
                       sni_matches=False)
            return
        try:
            up_r, up_w = await asyncio.wait_for(self.opener(addrs[0], port), HEADER_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            rec.update(decision="refused", reason="upstream connect failed")
            return
        rec["decision"] = "allowed" if listed else "allowed (log mode: enforce would deny)"
        up_w.write(hello)
        await up_w.drain()
        counts = {"up": len(hello), "down": 0}
        await asyncio.gather(self._pipe(reader, up_w, counts, "up"), self._pipe(up_r, writer, counts, "down"))
        rec.update(bytes_up=counts["up"], bytes_down=counts["down"])

    @staticmethod
    async def _pipe(src, dst, counts, key) -> None:
        try:
            while True:
                data = await asyncio.wait_for(src.read(65536), IDLE_TIMEOUT)
                if not data:
                    break
                counts[key] += len(data)
                dst.write(data)
                await dst.drain()
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            try:
                dst.close()
            except OSError:
                pass

    async def _refuse(self, writer, rec, code: int, reason: str) -> None:
        rec.update(decision="refused", status=code, reason=reason)
        writer.write(f"HTTP/1.1 {code} Refused\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()

    async def serve(self, host: str = "0.0.0.0", port: int = PORT) -> asyncio.base_events.Server:
        return await asyncio.start_server(self.handle, host, port, limit=MAX_HEADER)


def main() -> int:
    try:
        proxy = Proxy(os.environ.get("EGRESS_MODE", ""), parse_allow(os.environ.get("EGRESS_ALLOW", "")),
                      os.environ.get("EGRESS_FAMILY", ""))
    except ValueError as e:
        print(f"egress proxy: {e}", file=sys.stderr)
        return 2

    async def run():
        server = await proxy.serve()
        print(json.dumps({"ts": round(time.time(), 3), "family": proxy.family, "mode": proxy.mode,
                          "allow": list(proxy.allow), "event": "listening", "port": PORT}), flush=True)
        async with server:
            await server.serve_forever()

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
