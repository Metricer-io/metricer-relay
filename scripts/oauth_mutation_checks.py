"""Apply one mutation at a time to the OAuth code; tests/test_oauth.py must fail for each. Restores files always."""
import subprocess, sys
from pathlib import Path

REPO = Path.home() / "code" / "metricer-relay"
O, S, C = "src/metricer_relay/oauth.py", "src/metricer_relay/server.py", "src/metricer_relay/config.py"
MUTS = [
    ("registration ignores redirect allowlist", O, "if not uris or not all(self._redirect_allowed(u) for u in uris):", "if not uris:"),
    ("consent accepts wrong credentials", O, "        if not (ok_pass and ok_totp):\n", "        if False:\n"),
    ("TOTP not required", O, 'ok_totp = ok_pass and self._check_totp(str(form.get("totp", "")))', "ok_totp = ok_pass"),
    ("TOTP codes replayable", O, 'return self.store.x("INSERT OR IGNORE INTO totp_used (step) VALUES (?)", (s,)) == 1', "return True"),
    ("no sign-in lockout", O, '>= self.settings.failures_before_lockout', '>= 10**6'),
    ("request not spent after 3 failures", O, "if _failures + 1 >= 3:", "if False:"),
    ("authorization code reusable", O, 'if self.store.x("UPDATE codes SET used = 1 WHERE code_hash = ? AND used = 0", (h,)) != 1:', "if False:"),
    ("refresh reuse does not revoke family", O, "        if used and not revoked:  # reuse of a rotated refresh token: assume theft, end the whole family\n            self.store.revoke_family(family)\n            return None\n", "        if used and not revoked:\n            return None\n"),
    ("access tokens never expire", O, "        if revoked or expires < self._now():\n            return None\n        return AccessToken(", "        if revoked:\n            return None\n        return AccessToken("),
    ("revocation is a no-op", O, "            if rows:\n                self.store.revoke_family(rows[0][0])", "            if rows:\n                pass"),
    ("authorize ignores resource", O, 'if params.resource and params.resource.rstrip("/") != self.resource:', "if False:"),
    ("consent CSP drops redirect chain", O, 'form_action = " ".join(("\'self\'", *targets))', "form_action = \"'self'\""),
    ("caller ignores oauth claim", S, 'return tok.claims.get("relay_caller") or tok.client_id', "return tok.client_id"),
    ("oauth allowed with real workers", C, 'if self.oauth is not None and (self.worker != "fake" or self.claude_backend != "off"):', "if False:"),
    ("owner file mode not checked", O, "if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):", "if False:"),
]

def run():
    r = subprocess.run([str(REPO / ".venv/bin/python"), "-m", "pytest", "-q", "-x", "tests/test_oauth.py"],
                       cwd=REPO, capture_output=True, text=True)
    return r.returncode, (r.stdout.strip().splitlines() or [""])[-1]

assert run()[0] == 0, "baseline must pass"
caught = 0
for name, rel, old, new in MUTS:
    f = REPO / rel
    orig = f.read_text()
    assert orig.count(old) == 1, f"mutation target not unique: {name}"
    try:
        f.write_text(orig.replace(old, new))
        rc, last = run()
    finally:
        f.write_text(orig)
    ok = rc != 0
    caught += ok
    print(f"{'CAUGHT ' if ok else 'MISSED '} {name}: {last}")
print(f"{caught}/{len(MUTS)} mutations caught")
assert run()[0] == 0, "restored code must pass"
sys.exit(0 if caught == len(MUTS) else 1)
