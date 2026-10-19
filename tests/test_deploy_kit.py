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
    for name, worker in (("relay.fake.toml", "fake"), ("relay.codex.toml", "codex")):
        cfg = load_config(KIT / name)
        assert cfg.isolation == "linux-container" and cfg.worker == worker
        assert cfg.claude_backend == "off" and cfg.token_file is None  # no listener
        assert str(cfg.context_root).endswith("contexts/synthetic")


def test_worker_conf_example_matches_helper_keys_and_option_b():
    keys = re.search(r'^KEYS="([^"]+)"', (KIT / "relay-worker-run").read_text(), re.M).group(1).split()
    conf = (KIT / "worker.conf.example").read_text()
    used = [l.split("=", 1)[0] for l in conf.splitlines() if l and not l.startswith("#")]
    assert set(used) <= set(keys)
    assert "CRED_MODE=rw" in conf  # option B: dedicated ChatGPT device login on the VPS


def test_sudoers_allows_only_the_helper():
    rules = [l for l in (KIT / "sudoers.relay").read_text().splitlines() if l and not l.startswith("#")]
    assert rules == ["Defaults!/usr/local/sbin/relay-worker-run !use_pty",
                     "relay ALL=(root) NOPASSWD: /usr/local/sbin/relay-worker-run"]


def test_kit_never_references_mac_credentials():
    for f in KIT.iterdir():
        text = f.read_text()
        assert ".metricer-relay/codex-home" not in text and "/Users/" not in text, f.name
