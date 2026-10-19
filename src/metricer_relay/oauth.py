"""OAuth 2.1 authorization server for the HTTP endpoint (Authorization Code + PKCE, dynamic
client registration). Only the owner (Jame) can approve access: registering a client grants
nothing, and every grant needs a consent page sign-in with the owner passphrase + a TOTP code.

Storage is a local SQLite file. Authorization codes, access tokens and refresh tokens are stored
only as SHA-256 hashes. Refresh tokens rotate; presenting a used one revokes its whole family.
The caller identity used for task ownership is `oauth:<client_id>`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import stat
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastmcp.server.auth import AccessToken, OAuthProvider
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .config import CALLBACK_REDIRECT_ORIGINS, OAuthSettings

SCOPE = "relay"
CALLER_CLAIM = "relay_caller"
CONSENT_PATH = "/oauth/consent"

SCRYPT = {"n": 2**15, "r": 8, "p": 1}
TOTP_DIGITS, TOTP_PERIOD = 6, 30


def _h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# ---- owner credentials -------------------------------------------------------------------------

def hash_passphrase(passphrase: str) -> dict:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **SCRYPT)
    return {"alg": "scrypt", **SCRYPT, "salt": salt.hex(), "hash": dk.hex()}


def verify_passphrase(passphrase: str, rec: dict) -> bool:
    dk = hashlib.scrypt(passphrase.encode("utf-8"), salt=bytes.fromhex(rec["salt"]), dklen=32,
                        n=rec["n"], r=rec["r"], p=rec["p"], maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(dk, bytes.fromhex(rec["hash"]))


def totp_at(secret_b32: str, step: int) -> str:
    """RFC 6238 TOTP (HMAC-SHA1, 6 digits, 30 s steps), compatible with standard authenticator apps."""
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 10**TOTP_DIGITS
    return str(code).zfill(TOTP_DIGITS)


def new_owner_record(passphrase: str) -> tuple[dict, str]:
    """Return (owner file content, TOTP secret in base32). The secret is shown once to the owner."""
    if len(passphrase) < 12:
        raise ValueError("passphrase must be at least 12 characters")
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    return {"version": 1, "passphrase": hash_passphrase(passphrase),
            "totp": {"secret": secret, "digits": TOTP_DIGITS, "period": TOTP_PERIOD}}, secret


def load_owner(path: Path) -> dict:
    st = path.stat()
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError(f"{path} must not be readable by group or others (chmod 600)")
    rec = json.loads(path.read_text(encoding="utf-8"))
    if rec.get("version") != 1 or rec.get("passphrase", {}).get("alg") != "scrypt" or not rec.get("totp", {}).get("secret"):
        raise ValueError(f"{path} is not a Relay owner file")
    return rec


# ---- storage -----------------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (client_id TEXT PRIMARY KEY, info TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS pending (req_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, params TEXT NOT NULL,
    expires REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS codes (code_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, data TEXT NOT NULL,
    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0, family TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens (token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
    family TEXT NOT NULL, scopes TEXT NOT NULL, resource TEXT, expires REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS tokens_family ON tokens(family);
CREATE TABLE IF NOT EXISTS sign_in_failures (ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS totp_used (step INTEGER PRIMARY KEY);
"""


class OAuthStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def q(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    def revoke_family(self, family: str) -> None:
        self.x("UPDATE tokens SET revoked = 1 WHERE family = ?", (family,))

    def revoke_client(self, client_id: str) -> int:
        n = self.x("UPDATE tokens SET revoked = 1 WHERE client_id = ? AND revoked = 0", (client_id,))
        self.x("DELETE FROM codes WHERE client_id = ?", (client_id,))
        self.x("DELETE FROM pending WHERE client_id = ?", (client_id,))
        self.x("DELETE FROM clients WHERE client_id = ?", (client_id,))
        return n

    def clients(self) -> list[dict]:
        out = []
        for cid, info, created in self.q("SELECT client_id, info, created FROM clients ORDER BY created"):
            i = json.loads(info)
            live = self.q("SELECT COUNT(*) FROM tokens WHERE client_id = ? AND revoked = 0 AND used = 0 AND expires > ?",
                          (cid, time.time()))[0][0]
            out.append({"client_id": cid, "client_name": i.get("client_name"), "redirect_uris": i.get("redirect_uris"),
                        "registered": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created)), "live_tokens": live})
        return out


# ---- provider ----------------------------------------------------------------------------------

class RelayOAuthProvider(OAuthProvider):
    def __init__(self, settings: OAuthSettings, db_path: Path, *, static_verifier=None, now=time.time):
        base = settings.base_url.rstrip("/")
        super().__init__(
            base_url=base,
            client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
        )
        self.settings = settings
        self.owner = load_owner(settings.owner_file)
        self.store = OAuthStore(db_path)
        self.resource = base + "/mcp"
        self._static = static_verifier
        self._now = now

    # -- registration (grants nothing by itself) --

    def _redirect_allowed(self, uri: str) -> bool:
        if uri in self.settings.redirect_uris:
            return True
        u = urlparse(uri)
        return (self.settings.allow_loopback_redirects and u.scheme == "http"
                and u.hostname in ("127.0.0.1", "localhost") and not u.username and not u.password)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        rows = self.store.q("SELECT info FROM clients WHERE client_id = ?", (client_id,))
        return OAuthClientInformationFull.model_validate_json(rows[0][0]) if rows else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        if not uris or not all(self._redirect_allowed(u) for u in uris):
            raise RegistrationError("invalid_redirect_uri", "redirect_uris must be on this server's allowlist")
        if set(client_info.grant_types) - {"authorization_code", "refresh_token"}:
            raise RegistrationError("invalid_client_metadata", "only authorization_code and refresh_token grants")
        if client_info.token_endpoint_auth_method not in ("none", "client_secret_post", "client_secret_basic"):
            raise RegistrationError("invalid_client_metadata", "unsupported token_endpoint_auth_method")
        if len(client_info.client_name or "") > 100:
            raise RegistrationError("invalid_client_metadata", "client_name too long")
        now = self._now()
        if self.store.q("SELECT COUNT(*) FROM clients")[0][0] >= self.settings.max_clients:
            raise RegistrationError("invalid_client_metadata", "client registration limit reached")
        if self.store.q("SELECT COUNT(*) FROM clients WHERE created > ?", (now - 3600,))[0][0] >= self.settings.registrations_per_hour:
            raise RegistrationError("invalid_client_metadata", "too many registrations; try later")
        self.store.x("INSERT INTO clients (client_id, info, created) VALUES (?, ?, ?)",
                     (client_info.client_id, client_info.model_dump_json(), now))

    # -- authorization: park the request until the owner signs in on the consent page --

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != self.resource:
            raise AuthorizeError("invalid_request", "resource must be " + self.resource)
        scopes = params.scopes or [SCOPE]
        if scopes != [SCOPE]:
            raise AuthorizeError("invalid_scope", "only the 'relay' scope exists")
        req = secrets.token_urlsafe(32)
        data = {"state": params.state, "scopes": scopes, "code_challenge": params.code_challenge,
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly}
        now = self._now()
        self.store.x("DELETE FROM pending WHERE expires < ?", (now,))
        self.store.x("INSERT INTO pending (req_hash, client_id, params, expires) VALUES (?, ?, ?, ?)",
                     (_h(req), client.client_id, json.dumps(data), now + self.settings.consent_ttl_s))
        return f"{self.settings.base_url.rstrip('/')}{CONSENT_PATH}?req={req}"

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        return [*super().get_routes(mcp_path),
                Route(CONSENT_PATH, endpoint=self._consent, methods=["GET", "POST"])]

    def _pending(self, req: str) -> tuple[dict, str, int] | None:
        rows = self.store.q("SELECT params, client_id, failures FROM pending WHERE req_hash = ? AND expires > ?",
                            (_h(req), self._now()))
        return (json.loads(rows[0][0]), rows[0][1], rows[0][2]) if rows else None

    def _locked_out(self) -> bool:
        since = self._now() - self.settings.lockout_window_s
        self.store.x("DELETE FROM sign_in_failures WHERE ts < ?", (since,))
        return self.store.q("SELECT COUNT(*) FROM sign_in_failures")[0][0] >= self.settings.failures_before_lockout

    def _check_totp(self, code: str) -> bool:
        code = code.strip().replace(" ", "")
        if not (code.isdigit() and len(code) == TOTP_DIGITS):
            return False
        step = int(self._now()) // TOTP_PERIOD
        for s in (step - 1, step, step + 1):
            if hmac.compare_digest(totp_at(self.owner["totp"]["secret"], s), code):
                # each code works once (no replay within its validity window)
                return self.store.x("INSERT OR IGNORE INTO totp_used (step) VALUES (?)", (s,)) == 1
        return False

    async def _consent(self, request: Request) -> Response:
        if request.method == "GET":
            req = request.query_params.get("req", "")
        else:
            form = await request.form()
            req = str(form.get("req", ""))
        p = self._pending(req) if req else None
        if p is None:
            return _page(400, "Request expired", "<p>This sign-in request is unknown or has expired. "
                                                 "Start the connection again from the client.</p>", ())
        data, client_id, _failures = p
        client = await self.get_client(client_id)
        if client is None:
            return _page(400, "Request expired", "<p>This client no longer exists.</p>", ())
        targets = _form_targets(data["redirect_uri"])
        if request.method == "GET":
            return self._consent_page(req, client, data, targets)

        action = form.get("action")
        if action == "deny":
            self.store.x("DELETE FROM pending WHERE req_hash = ?", (_h(req),))
            return _redirect(construct_redirect_uri(data["redirect_uri"], error="access_denied", state=data["state"]))
        if action != "approve":
            return _page(400, "Bad request", "<p>Unknown action.</p>", ())
        if self._locked_out():
            return self._consent_page(req, client, data, targets, error="Too many failed sign-ins. Try again in 15 minutes.",
                                      status=429)
        ok_pass = await asyncio.to_thread(verify_passphrase, str(form.get("passphrase", "")), self.owner["passphrase"])
        ok_totp = ok_pass and self._check_totp(str(form.get("totp", "")))
        if not (ok_pass and ok_totp):
            self.store.x("INSERT INTO sign_in_failures (ts) VALUES (?)", (self._now(),))
            self.store.x("UPDATE pending SET failures = failures + 1 WHERE req_hash = ?", (_h(req),))
            if _failures + 1 >= 3:  # this request is spent after three wrong attempts
                self.store.x("DELETE FROM pending WHERE req_hash = ?", (_h(req),))
                return _page(403, "Sign-in failed", "<p>Too many wrong attempts for this request. "
                                                    "Start the connection again from the client.</p>", ())
            return self._consent_page(req, client, data, targets, error="Passphrase or code is wrong.", status=403)

        if self.store.x("DELETE FROM pending WHERE req_hash = ?", (_h(req),)) != 1:
            return _page(400, "Request expired", "<p>This sign-in request was already used.</p>", ())
        code = secrets.token_urlsafe(32)
        self.store.x("INSERT INTO codes (code_hash, client_id, data, expires, family) VALUES (?, ?, ?, ?, ?)",
                     (_h(code), client_id, json.dumps(data), self._now() + self.settings.code_ttl_s, secrets.token_hex(16)))
        return _redirect(construct_redirect_uri(data["redirect_uri"], code=code, state=data["state"]), targets)

    def _consent_page(self, req, client, data, targets, *, error: str = "", status: int = 200) -> Response:
        e = html.escape
        reg = self.store.q("SELECT created FROM clients WHERE client_id = ?", (client.client_id,))
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(reg[0][0])) if reg else "?"
        body = (
            f"<p><b>{e(client.client_name or 'Unnamed client')}</b> wants access to Metricer Relay "
            f"(submit and read fake-worker tasks).</p>"
            f"<table><tr><td>Client id</td><td><code>{e(client.client_id)}</code></td></tr>"
            f"<tr><td>Registered</td><td>{e(when)}</td></tr>"
            f"<tr><td>Returns to</td><td><code>{e(data['redirect_uri'])}</code></td></tr></table>"
            f"<p>Approve only if you started this connection just now.</p>"
            + (f"<p class=err>{e(error)}</p>" if error else "")
            + f"<form method=post action='{CONSENT_PATH}'><input type=hidden name=req value='{e(req)}'>"
            "<label>Owner passphrase<br><input type=password name=passphrase autocomplete=current-password></label>"
            "<label>Authenticator code<br><input name=totp inputmode=numeric autocomplete=one-time-code maxlength=8></label>"
            "<button name=action value=approve>Approve</button> <button name=action value=deny>Deny</button></form>"
        )
        return _page(status, "Approve Relay access", body, targets)

    # -- codes and tokens --

    def _issue(self, client_id: str, family: str, scopes: list[str]) -> OAuthToken:
        now = self._now()
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        for tok, kind, ttl in ((access, "access", self.settings.access_ttl_s), (refresh, "refresh", self.settings.refresh_ttl_s)):
            self.store.x("INSERT INTO tokens (token_hash, kind, client_id, family, scopes, resource, expires, created) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (_h(tok), kind, client_id, family, " ".join(scopes), self.resource, now + ttl, now))
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=self.settings.access_ttl_s,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        rows = self.store.q("SELECT data, expires, used, family FROM codes WHERE code_hash = ? AND client_id = ?",
                            (_h(authorization_code), client.client_id))
        if not rows:
            return None
        data, expires, used, family = rows[0]
        if used:  # a replayed code: revoke whatever it already produced
            self.store.revoke_family(family)
            return None
        d = json.loads(data)
        return AuthorizationCode(code=authorization_code, scopes=d["scopes"], expires_at=expires, client_id=client.client_id,
                                 code_challenge=d["code_challenge"], redirect_uri=d["redirect_uri"],
                                 redirect_uri_provided_explicitly=d["redirect_uri_provided_explicitly"],
                                 resource=self.resource)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        h = _h(authorization_code.code)
        if self.store.x("UPDATE codes SET used = 1 WHERE code_hash = ? AND used = 0", (h,)) != 1:
            raise TokenError("invalid_grant", "authorization code already used")
        family = self.store.q("SELECT family FROM codes WHERE code_hash = ?", (h,))[0][0]
        return self._issue(client.client_id, family, authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        rows = self.store.q("SELECT family, scopes, expires, used, revoked FROM tokens "
                            "WHERE token_hash = ? AND kind = 'refresh' AND client_id = ?", (_h(refresh_token), client.client_id))
        if not rows:
            return None
        family, scopes, expires, used, revoked = rows[0]
        if used and not revoked:  # reuse of a rotated refresh token: assume theft, end the whole family
            self.store.revoke_family(family)
            return None
        if revoked or expires < self._now():
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=scopes.split(), expires_at=int(expires))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        h = _h(refresh_token.token)
        if self.store.x("UPDATE tokens SET used = 1 WHERE token_hash = ? AND kind = 'refresh' AND used = 0 AND revoked = 0", (h,)) != 1:
            raise TokenError("invalid_grant", "refresh token already used")
        family = self.store.q("SELECT family FROM tokens WHERE token_hash = ?", (h,))[0][0]
        return self._issue(client.client_id, family, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        rows = self.store.q("SELECT client_id, scopes, resource, expires, revoked FROM tokens "
                            "WHERE token_hash = ? AND kind = 'access'", (_h(token),))
        if not rows:
            return None
        client_id, scopes, resource, expires, revoked = rows[0]
        if revoked or expires < self._now():
            return None
        return AccessToken(token=token, client_id=client_id, scopes=scopes.split(), expires_at=int(expires),
                           resource=resource, claims={CALLER_CLAIM: "oauth:" + client_id})

    async def verify_token(self, token: str) -> AccessToken | None:
        tok = await self.load_access_token(token)
        if tok is None and self._static is not None:
            # Operator tokens from [http] token_file (root-only files on the VPS, never in chat).
            tok = await self._static.verify_token(token)
            if tok is not None:
                tok = tok.model_copy(update={"resource": self.resource})
        return tok

    async def revoke_token(self, token) -> None:
        if isinstance(token, AccessToken) or isinstance(token, RefreshToken):
            rows = self.store.q("SELECT family FROM tokens WHERE token_hash = ?", (_h(token.token),))
            if rows:
                self.store.revoke_family(rows[0][0])


# ---- HTML helpers ------------------------------------------------------------------------------

def _form_targets(redirect_uri: str) -> tuple[str, ...]:
    u = urlparse(redirect_uri)
    origin = f"{u.scheme}://{u.netloc}"
    return (origin, *CALLBACK_REDIRECT_ORIGINS.get(origin, ()))


def _headers(targets) -> dict:
    form_action = " ".join(("'self'", *targets))
    return {"Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}; "
                                       "frame-ancestors 'none'; base-uri 'none'",
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


def _redirect(url: str, targets=()) -> Response:
    return RedirectResponse(url, status_code=303, headers=_headers(targets))


def _page(status: int, title: str, body: str, targets) -> HTMLResponse:
    doc = (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
           f"<title>{html.escape(title)}</title><style>body{{font-family:system-ui;max-width:32rem;margin:2rem auto;padding:0 1rem}}"
           "label{display:block;margin:.8rem 0}input{width:100%;padding:.4rem}button{margin-top:.8rem;padding:.4rem 1rem}"
           "td{padding:.2rem .6rem .2rem 0;vertical-align:top}code{word-break:break-all}.err{color:#b00}</style></head>"
           f"<body><h1>{html.escape(title)}</h1>{body}</body></html>")
    return HTMLResponse(doc, status_code=status, headers=_headers(targets))
