"""Static checks on the VPS deployment kit (deploy/vps). Nothing here touches a server."""

import re
import subprocess
from pathlib import Path

import pytest

from metricer_relay.config import load_config

KIT = Path(__file__).resolve().parents[1] / "deploy" / "vps"


@pytest.mark.parametrize("script", ["relay-worker-run", "relay-firewall", "install.sh", "validate-fake.sh",
                                    "real-smoke.sh", "uninstall.sh", "common.sh"])
def test_scripts_parse(script):
    assert subprocess.run(["/bin/bash", "-n", str(KIT / script)]).returncode == 0


def test_vps_configs_load_with_linux_isolation():
    for name, worker, claude in (("relay.fake.toml", "fake", "off"), ("relay.codex.toml", "codex", "off"),
                                 ("relay.claude-fake.toml", "fake", "fake"), ("relay.claude.toml", "fake", "claude")):
        cfg = load_config(KIT / name)
        assert cfg.isolation == "linux-container" and cfg.worker == worker
        assert cfg.claude_backend == claude and cfg.token_file is None  # no listener
        assert str(cfg.context_root).endswith("contexts/synthetic")
    real = load_config(KIT / "relay.claude.toml")
    assert real.claude_model == "claude-sonnet-5-5" and real.claude_max_budget_usd == 0.5


def test_worker_conf_example_matches_helper_keys_and_option_b():
    keys = re.search(r'^KEYS="([^"]+)"', (KIT / "relay-worker-run").read_text(), re.M).group(1).split()
    conf = (KIT / "worker.conf.example").read_text()
    used = [l.split("=", 1)[0] for l in conf.splitlines() if l and not l.startswith("#")]
    assert set(used) <= set(keys)
    assert "CRED_MODE=rw" in conf  # option B: dedicated ChatGPT device login on the VPS
    assert "CLAUDE_CRED_DIR=/srv/metricer-relay/credentials/claude-home" in conf  # its own login folder


def test_sudoers_allows_only_the_helper():
    rules = [l for l in (KIT / "sudoers.relay").read_text().splitlines() if l and not l.startswith("#")]
    assert rules == ["Defaults!/usr/local/sbin/relay-worker-run !use_pty",
                     "relay ALL=(root) NOPASSWD: /usr/local/sbin/relay-worker-run"]


def test_kit_never_references_mac_credentials():
    for f in KIT.iterdir():
        text = f.read_text()
        assert ".metricer-relay/codex-home" not in text and "/Users/" not in text, f.name


# --- checkpoint 3 refuses without a recorded, still-matching checkpoint 2 ----------------------

@pytest.fixture
def kit(tmp_path):
    """A fake deployment layout plus stub sha256sum/docker, so common.sh's guard runs without root."""
    import os
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sha256sum").write_text('#!/bin/sh\nexec shasum -a 256 "$@"\n')
    (bin_ / "docker").write_text('#!/bin/sh\n[ "$1" = image ] && cat "' + str(tmp_path) + '/image-$5" 2>/dev/null || exit 1\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    opt, srv, etc = tmp_path / "opt", tmp_path / "srv", tmp_path / "etc"
    (opt / "releases" / "metricer-relay-20261020-aaaaaaaaaaaa").mkdir(parents=True)
    (opt / "app").symlink_to(opt / "releases" / "metricer-relay-20261020-aaaaaaaaaaaa")
    srv.mkdir(); etc.mkdir()
    (etc / "worker.conf").write_text("IMAGE_CODEX=w:codex\nIMAGE_FAKE=w:fake\n")
    (etc / "firewall.conf").write_text("DNS_SERVERS=1.2.3.4\n")
    (srv / "relay.codex.toml").write_text("x")
    (tmp_path / "image-w:codex").write_text("sha256:" + "c" * 64)
    (tmp_path / "image-w:fake").write_text("sha256:" + "f" * 64)
    helper, fw, sudoers = tmp_path / "helper", tmp_path / "fw", tmp_path / "sudoers"
    for p in (helper, fw, sudoers):
        p.write_text(p.name)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "OPT": str(opt), "SRV": str(srv), "ETC": str(etc),
           "CKPT_DIR": str(tmp_path / "ckpt"), "CKPT_OWNER_UID": str(os.getuid()),
           "HELPER_BIN": str(helper), "FIREWALL_BIN": str(fw), "SUDOERS_FILE": str(sudoers)}

    def sh(code):
        return subprocess.run(["/bin/bash", "-c", f'source "{KIT}/common.sh"; {code}'],
                              capture_output=True, text=True, env=env)
    return {"sh": sh, "tmp": tmp_path, "helper": helper, "opt": opt, "etc": etc}


def test_real_run_refuses_without_a_passed_fake_validation(kit):
    r = kit["sh"]("require_checkpoint2")
    assert r.returncode != 0 and "no successful fake-validation checkpoint" in r.stderr
    assert kit["sh"]("record_checkpoint2 task_x /evidence").returncode == 0
    r = kit["sh"]("require_checkpoint2")
    assert r.returncode == 0 and "checkpoint 2 record ok" in r.stdout, r.stderr


@pytest.mark.parametrize("change,needle", [
    ("helper", "helper_sha256"),
    ("image", "image_codex"),
    ("release", "release="),
    ("status", "does not say passed"),
    ("perms", "writable by others"),
])
def test_real_run_refuses_when_the_deployment_changed(kit, change, needle):
    assert kit["sh"]("record_checkpoint2 task_x /evidence").returncode == 0
    rec = kit["tmp"] / "ckpt" / "checkpoint2-fake-validation.passed"
    if change == "helper":
        kit["helper"].write_text("modified helper")
    elif change == "image":
        (kit["tmp"] / "image-w:codex").write_text("sha256:" + "d" * 64)
    elif change == "release":
        (kit["opt"] / "releases" / "metricer-relay-20261021-bbbbbbbbbbbb").mkdir()
        (kit["opt"] / "app").unlink()
        (kit["opt"] / "app").symlink_to(kit["opt"] / "releases" / "metricer-relay-20261021-bbbbbbbbbbbb")
    elif change == "status":
        rec.write_text(rec.read_text().replace("status=passed", "status=failed"))
    elif change == "perms":
        rec.chmod(0o666)
    r = kit["sh"]("require_checkpoint2")
    assert r.returncode != 0 and needle in r.stderr, r.stderr


def test_real_smoke_script_calls_the_guard_before_anything_else():
    lines = (KIT / "real-smoke.sh").read_text().splitlines()
    first = next(i for i, l in enumerate(lines) if l.startswith("require_checkpoint2"))
    assert all("as_relay" not in l and "run_inspected_task" not in l for l in lines[:first])
    assert any('-e "$MARK"' in l and "die" in l for l in lines)  # one run only, recorded root-side
    assert any("CKPT3_CLAUDE" in l and "MARK=" in l for l in lines)  # Claude has its own marker


def test_install_renders_worker_conf_without_placeholders(tmp_path):
    """Run install.sh's own sed + placeholder check on the example (regression: a comment held '<tag>')."""
    lines = (KIT / "install.sh").read_text().splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith('sed -e "s/^IMAGE_CODEX_ID='))
    end = next(i for i, l in enumerate(lines) if "still has placeholders" in l)
    snippet = "\n".join(lines[start:end + 1]).replace('$(id -u relay)', '997').replace('$(id -g relay)', '981')
    script = f'''set -euo pipefail
die() {{ echo "STOPPED: $*" >&2; exit 1; }}
APP={KIT.parents[1]}; ETC={tmp_path}; CODEX_ID=sha256:{"c" * 64}; FAKE_ID=sha256:{"f" * 64}
CLAUDE_ID=sha256:{"d" * 64}; CLAUDE_FAKE_ID=sha256:{"e" * 64}
{snippet}
echo rendered-ok'''
    r = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0 and "rendered-ok" in r.stdout, r.stderr
    conf = (tmp_path / "worker.conf.new").read_text()
    body = [l for l in conf.splitlines() if l and not l.startswith("#")]
    assert "RUN_UID=997" in body and f"IMAGE_CODEX_ID=sha256:{'c' * 64}" in body
    assert f"IMAGE_CLAUDE_ID=sha256:{'d' * 64}" in body and f"IMAGE_CLAUDE_FAKE_ID=sha256:{'e' * 64}" in body
    assert not any("<" in l for l in body)
    # The real placeholder check still fires on an unfilled value.
    (tmp_path / "bad").write_text("RUN_UID=<uid of relay>\n")
    r = subprocess.run(["/bin/bash", "-c", f"grep -v '^#' {tmp_path}/bad | grep -q '<'"])
    assert r.returncode == 0


def test_worker_images_carry_the_prune_exclusion_label():
    text = (KIT / "Dockerfile.worker").read_text()
    codex_stage = text.split("AS codex", 1)[1].split("FROM ", 1)[0]
    assert 'LABEL metricer-relay.worker-image="1"' in codex_stage
    assert "FROM codex AS fake" in text  # fake inherits the label
    claude_stage = text.split("AS claude\n", 1)[1].split("FROM ", 1)[0]
    assert 'LABEL metricer-relay.worker-image="1"' in claude_stage
    assert "FROM claude AS claude-fake" in text


def test_claude_binary_is_pinned_by_version_and_checksum():
    text = (KIT / "Dockerfile.worker").read_text()
    assert "ARG CLAUDE_VERSION=2.1.303" in text
    assert re.search(r"ARG CLAUDE_SHA256=[0-9a-f]{64}\n", text)
    assert 'sha256sum -c -' in text.split("AS fetch-claude", 1)[1].split("FROM ", 1)[0]
    # The Codex stages come first and do not depend on any Claude stage.
    codex_part = text.split("AS fetch-claude", 1)[0].split("FROM ${BASE} AS fetch", 1)[1]
    assert not any("claude" in l for l in codex_part.splitlines() if not l.startswith("#"))


def test_claude_real_run_needs_its_own_fake_validation(kit):
    assert kit["sh"]("record_checkpoint2 task_x /evidence").returncode == 0  # a Codex pass ...
    r = kit["sh"]('require_checkpoint2 "$CKPT2_CLAUDE"')
    assert r.returncode != 0 and "no successful fake-validation checkpoint" in r.stderr  # ... does not unlock Claude
    assert kit["sh"]('record_checkpoint2 task_y /evidence "$CKPT2_CLAUDE"').returncode == 0
    assert kit["sh"]('require_checkpoint2 "$CKPT2_CLAUDE"').returncode == 0


def test_isolation_probe_targets_real_host_paths_and_docker_init():
    """Regressions from the first VPS readiness run: Debian's own empty /srv and Docker's
    --init binary at /usr/sbin/docker-init are not host exposure."""
    helper = (KIT / "relay-worker-run").read_text()
    probe = helper.split("PROBE='", 1)[1].split("\n'\n", 1)[0]
    assert " /srv " not in probe.split("for p in", 1)[1].split(";", 1)[0] + " "
    for path in ("/srv/metricer-relay", "/opt/metricer-relay", "/etc/metricer-relay", "/var/run/docker.sock"):
        assert path in probe
    assert 'ls -A /srv' in probe  # a non-empty /srv still fails
    assert "^/(usr/)?sbin/docker-init$" in probe
