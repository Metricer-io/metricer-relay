import os
import stat
from pathlib import Path

from metricer_relay.__main__ import readiness


def test_fake_worker_ready_and_reports_synthetic(make_cfg):
    r = readiness(make_cfg())
    assert r["ready"], r
    assert "SYNTHETIC" in r["checks"]["context_registry"]["detail"]


def test_missing_codex_is_not_ready(make_cfg, tmp_path):
    r = readiness(make_cfg(worker="codex", codex_bin=tmp_path / "nope" / "codex", codex_home=tmp_path / "relay-codex"))
    assert not r["ready"] and not r["checks"]["codex_bin"]["ok"]


def test_logged_out_codex_is_not_ready(make_cfg, tmp_path):
    (tmp_path / "relay-codex").mkdir()
    fake = tmp_path / "codex-cli" / "bin" / "codex"
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'codex-cli 0.0-test'; exit 0; fi\necho 'Not logged in'; exit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    r = readiness(make_cfg(worker="codex", codex_bin=fake, codex_home=tmp_path / "relay-codex"))
    assert r["checks"]["codex_version"]["ok"]
    assert not r["checks"]["codex_auth"]["ok"] and not r["ready"]


def test_registry_problem_is_not_ready(make_cfg, ctx_root):
    (ctx_root / "registry.toml").write_text("[package]\nsynthetic = 'yes'\n")
    r = readiness(make_cfg())
    assert not r["ready"]
