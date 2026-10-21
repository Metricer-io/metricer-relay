"""CLI: serve (stdio or loopback HTTP), readiness, add-token, oauth, ghl-acceptance record."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from .config import ConfigError, RelayConfig, load_config
from .registry import ContextRejected, RegistryError, load_registry
from .store import Store, group_alive
from .workers import container as container_mod
from .workers import worker_profile
from .workers.sandbox import SandboxError
from .workers.sandbox import probe as sandbox_probe


def readiness(cfg: RelayConfig) -> dict:
    """Local checks only, no provider calls. Never reads or prints Codex credential files."""
    checks: dict[str, dict] = {}

    def add(name: str, ok: bool, detail: str) -> None:
        checks[name] = {"ok": ok, "detail": detail}

    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        probe = cfg.data_dir / ".write-probe"
        probe.write_text("ok")
        probe.unlink()
        add("data_dir", True, str(cfg.data_dir))
    except OSError as e:
        add("data_dir", False, f"not writable: {e.strerror}")

    try:
        reg = load_registry(cfg.context_root)
        add("context_registry", True, f"package {reg.package_id!r} v{reg.package_version}, {len(reg.entries)} entries"
            + (" (SYNTHETIC fixture: real Russell context still missing)" if reg.synthetic
               else f" (status {reg.status}{'; inspection only, cannot run' if reg.status != 'approved' else ''})"))
    except (RegistryError, ContextRejected) as e:
        add("context_registry", False, str(e))

    add("worker", True, cfg.worker if cfg.worker == "codex" else f"fake ({cfg.fake_mode}); no provider calls")

    if cfg.isolation == "linux-container":
        _container_readiness(cfg, add, checks)
        return _finish(cfg, checks)

    # Isolation: the same per-task profile a job gets, checked with local commands only.
    probe_dir = cfg.data_dir / "sandbox-probe"
    shutil.rmtree(probe_dir, ignore_errors=True)
    extra = []
    b = cfg.codex_bin
    if cfg.worker == "codex":
        if b is None or not (b.is_file() and os.access(b, os.X_OK)):
            add("codex_bin", False, "codex_bin is not an executable file")
            b = None
        home = cfg.codex_home
        if home is None or not home.is_dir():
            add("codex_home", False, f"dedicated CODEX_HOME {home} does not exist; create it and run "
                                     f"`CODEX_HOME={home} codex login` yourself")
        else:
            add("codex_home", True, f"dedicated CODEX_HOME {home}")
        if b is not None:
            env = {"CODEX_HOME": str(home), "NO_COLOR": "1"}
            extra = [("codex_version", [str(b), "--version"], env), ("codex_auth", [str(b), "login", "status"], env)]
    try:
        checks.update(sandbox_probe(probe_dir=probe_dir, profile_for=lambda ws: worker_profile(cfg, ws), extra_cmds=extra))
    except (OSError, SandboxError) as e:
        add("sandbox", False, f"could not check isolation: {e}")
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
    if cfg.claude_backend != "off":
        _claude_readiness(cfg, add, checks)
    if "codex_auth" in checks:
        d = checks["codex_auth"]["detail"].lower()
        logged_in = checks["codex_auth"]["ok"] and "logged in" in d and "not logged in" not in d
        # Report only the login method, never any account detail.
        method = "ChatGPT" if "chatgpt" in d else ("API key" if "api key" in d else "unknown method")
        add("codex_auth", logged_in, f"logged in ({method}), inside the sandbox" if logged_in
            else "not logged in; run `CODEX_HOME=<codex home> codex login` yourself")

    try:
        st = Store(cfg.db_path)
        live = [o for o in st.orphans() if o["pid"] and group_alive(o["pid"])]
        add("orphan_workers", not live, "none" if not live else
            "worker(s) from before a restart still running: " + ", ".join(f"{o['job_id']} (pgid {o['pid']})" for o in live))
    except Exception as e:  # report, never crash readiness
        add("orphan_workers", False, f"could not check: {type(e).__name__}")

    return _finish(cfg, checks)


def _finish(cfg: RelayConfig, checks: dict) -> dict:
    ready = all(c["ok"] for c in checks.values())
    if cfg.oauth is not None:
        try:
            from .oauth import load_owner

            load_owner(cfg.oauth.owner_file)
            http = {"ok": True, "detail": f"OAuth for {cfg.oauth.base_url}/mcp; owner file present (mode 0600)"}
        except (OSError, ValueError) as e:
            http = {"ok": False, "detail": f"OAuth owner file not usable ({e}); run `oauth owner-setup` yourself"}
        return {"ready": ready, "checks": checks, "http_mode": http}
    http_ok = bool(cfg.token_file and cfg.token_file.is_file())
    http = {"ok": http_ok, "detail": "hashed token file present" if http_ok else "no token file; run add-token before serve --http"}
    return {"ready": ready, "checks": checks, "http_mode": http}


def _container_readiness(cfg: RelayConfig, add, checks: dict) -> None:
    """Linux: the helper checks image, network, firewall, credentials and isolation from inside a
    container (no model call). Relay checks the helper is root-owned and not writable by it."""
    for name, p in (("container_helper_file", cfg.container_helper), ("container_helper_conf_file", cfg.container_helper_conf)):
        try:
            st = p.stat()
            ok = st.st_uid == 0 and not (st.st_mode & 0o022)
            add(name, ok, f"{p} root-owned, not group/world-writable" if ok else f"{p} must be root-owned and not writable by others")
        except OSError:
            add(name, False, f"{p} not found")
    # Codex-family checks for Codex configs; Claude-family checks whenever the Claude worker is on.
    # A Claude config (worker = "fake", [claude] backend on) does not depend on the Codex login.
    if cfg.worker == "codex" or cfg.claude_backend == "off":
        checks.update(container_mod.helper_check(cfg))
    if cfg.claude_backend != "off":
        checks.update(container_mod.helper_check(cfg, "claude"))
    running = container_mod.running_containers(cfg)
    if running is None:
        add("orphan_workers", False, "the container helper could not list worker containers")
    else:
        add("orphan_workers", not running, "none" if not running else "worker container(s) still running: " + ", ".join(running))


def _claude_readiness(cfg: RelayConfig, add, checks: dict) -> None:
    """Same isolation probe with the Claude worker's own profile; check names are prefixed claude_."""
    extra = []
    if cfg.claude_backend == "claude":
        b, cd = cfg.claude_bin, cfg.claude_config_dir
        if b is None or not (b.is_file() and os.access(b, os.X_OK)):
            add("claude_bin", False, "[claude] bin is not an executable file")
            b = None
        if cd is None or not cd.is_dir():
            add("claude_config_dir", False, f"dedicated CLAUDE_CONFIG_DIR {cd} does not exist; create it and run "
                                            f"`CLAUDE_CONFIG_DIR={cd} claude auth login` yourself")
        else:
            add("claude_config_dir", True, f"dedicated CLAUDE_CONFIG_DIR {cd}")
        if b is not None:
            env = {"CLAUDE_CONFIG_DIR": str(cd), "CLAUDE_CODE_TMPDIR": "{ws}/tmp", "NO_COLOR": "1",
                   "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
            extra = [("version", [str(b), "--version"], env), ("auth", [str(b), "auth", "status", "--json"], env)]
    probe_dir = cfg.data_dir / "sandbox-probe-claude"
    shutil.rmtree(probe_dir, ignore_errors=True)
    try:
        res = sandbox_probe(probe_dir=probe_dir, profile_for=lambda ws: worker_profile(cfg, ws, "claude"),
                            extra_cmds=extra, raw_output=True)
    except (OSError, SandboxError) as e:
        res = {"sandbox": {"ok": False, "detail": f"could not check isolation: {e}"}}
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
    auth = res.pop("auth", None)
    for k, v in res.items():
        v.pop("raw", None)
        checks["claude_" + k] = v
    if auth is not None:
        try:
            st = json.loads(auth.get("raw", ""))
        except ValueError:
            st = {}
        ok = auth["ok"] and st.get("loggedIn") is True
        # Report only the login method, never the account email.
        add("claude_auth", ok, f"logged in ({st.get('authMethod', 'unknown method')}), inside the sandbox" if ok
            else "not logged in; run `CLAUDE_CONFIG_DIR=<config dir> claude auth login` yourself")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="metricer-relay")
    ap.add_argument("--config", type=Path, default=Path("relay.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="run the MCP server")
    sv.add_argument("--http", action="store_true", help="streamable HTTP on the configured loopback host (token auth)")
    sub.add_parser("readiness", help="local readiness checks")
    at = sub.add_parser("add-token", help="create an HTTP bearer token; prints it once, stores only its hash")
    at.add_argument("client_id")
    oa = sub.add_parser("oauth", help="OAuth owner setup and client administration")
    oa_sub = oa.add_subparsers(dest="oauth_cmd", required=True)
    oa_sub.add_parser("owner-setup", help="set the owner passphrase and TOTP secret (interactive; run it yourself)")
    oa_sub.add_parser("clients", help="list registered clients (no secrets)")
    rv = oa_sub.add_parser("revoke-client", help="delete a client and revoke all its tokens")
    rv.add_argument("client_id")
    ga = sub.add_parser("ghl-acceptance", help="record the separate browser validation of a Gusten build's GHL page")
    ga_sub = ga.add_subparsers(dest="ga_cmd", required=True)
    gr = ga_sub.add_parser("record", help="validate a browser report (JSON) against the job's validated draft and store it")
    gr.add_argument("job_id")
    gr.add_argument("report", type=Path)
    a = ap.parse_args(argv)

    try:
        cfg = load_config(a.config)
    except (OSError, ConfigError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2

    if a.cmd == "readiness":
        r = readiness(cfg)
        print(json.dumps(r, indent=2))
        return 0 if r["ready"] else 1

    if a.cmd == "add-token":
        from .server import new_token_line

        if cfg.token_file is None:
            print("set [http] token_file in the config first", file=sys.stderr)
            return 2
        token, line = new_token_line(a.client_id)
        cfg.token_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(cfg.token_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(line + "\n")
        print(f"token for {a.client_id} (shown once; store it in the client's secret store):\n{token}", file=sys.stderr)
        return 0

    if a.cmd == "oauth":
        return _oauth_cmd(cfg, a)

    if a.cmd == "ghl-acceptance":
        from .ghl_acceptance import record_file
        try:
            print(json.dumps(record_file(cfg, a.job_id, a.report), indent=2))
        except (OSError, ValueError) as e:
            print(f"ghl acceptance refused: {e}", file=sys.stderr)
            return 1
        return 0

    from .server import build_server

    if a.http:
        mcp = build_server(cfg, http_auth=True)
        mcp.run(transport="http", host=cfg.http_host, port=cfg.http_port)
    else:
        mcp = build_server(cfg)
        mcp.run(transport="stdio")
    return 0


def _oauth_cmd(cfg: RelayConfig, a) -> int:
    if cfg.oauth is None:
        print("enable [oauth] in the config first", file=sys.stderr)
        return 2
    from . import oauth as oauth_mod

    if a.oauth_cmd == "owner-setup":
        import getpass

        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            print("owner-setup is interactive: run it yourself in a terminal", file=sys.stderr)
            return 2
        path = cfg.oauth.owner_file
        if path.exists() and input(f"{path} exists; replace it (old passphrase and authenticator entry stop working)? [y/N] ").strip().lower() != "y":
            return 1
        pw = getpass.getpass("New owner passphrase (12+ characters): ")
        if pw != getpass.getpass("Repeat: "):
            print("passphrases differ", file=sys.stderr)
            return 1
        try:
            rec, secret = oauth_mod.new_owner_record(pw)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)
        uri = f"otpauth://totp/Metricer%20Relay:owner?secret={secret}&issuer=Metricer%20Relay&digits=6&period=30"
        print("Add this to your authenticator app (shown once, only in this terminal):\n"
              f"  secret: {secret}\n  uri:    {uri}", file=sys.stderr)
        code = input("Enter the 6-digit code your app now shows, to confirm: ").strip()
        step = int(__import__("time").time()) // 30
        if not any(oauth_mod.totp_at(secret, s) == code for s in (step - 1, step, step + 1)):
            print("code did not match; the owner file was written, rerun owner-setup to start over", file=sys.stderr)
            return 1
        print("owner sign-in set up", file=sys.stderr)
        return 0
    store = oauth_mod.OAuthStore(cfg.oauth_db_path)
    if a.oauth_cmd == "clients":
        print(json.dumps(store.clients(), indent=2))
        return 0
    n = store.revoke_client(a.client_id)
    print(f"client {a.client_id} removed; {n} token(s) revoked", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
