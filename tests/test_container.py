"""Linux-container isolation, tested locally without Docker:
- Relay's side (argv, manifest policy, cleanup, orphan blocking, readiness) with a stub sudo/helper;
- the real root helper (deploy/vps/relay-worker-run) with a stub `docker` that records its argv."""

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from metricer_relay.__main__ import readiness
from metricer_relay.config import ConfigError, Limits
from metricer_relay.service import RelayError
from metricer_relay.workers import sandboxed_command
from conftest import submit

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "deploy" / "vps" / "relay-worker-run"
FAKE = REPO / "src" / "metricer_relay" / "workers" / "fake_codex.py"
FAKE_CLAUDE = REPO / "src" / "metricer_relay" / "workers" / "fake_claude.py"


def _exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# --- Relay side with a stub sudo + helper ---------------------------------------------------

@pytest.fixture
def stub(tmp_path):
    """A stub sudo (drops -n, runs the rest) and a stub helper that runs the local fake worker
    for `run`, logs every call, lists task ids from a file and answers `check` with JSON."""
    log = tmp_path / "helper.log"
    running = tmp_path / "running.txt"
    running.write_text("")
    sudo = _exe(tmp_path / "sudo", '#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
    data = tmp_path / "data"
    helper = _exe(tmp_path / "relay-worker-run", f'''#!{sys.executable}
import json, os, sys
a = sys.argv[1:]
open({str(log)!r}, "a").write(" ".join(a) + "\\n")
if a[0] == "run":
    task, inner = a[1], a[a.index("--") + 1:]
    ws = os.path.join({str(data)!r}, "tasks", task)
    inner = [{sys.executable!r} if x == "/usr/bin/python3" else {str(FAKE)!r} if x == "/opt/relay-fake/fake_codex.py"
             else {str(FAKE_CLAUDE)!r} if x == "/opt/relay-fake/fake_claude.py"
             else x.replace("/work", ws, 1) if x.startswith("/work") else x for x in inner]
    os.execv(inner[0], inner)
elif a[0] == "list":
    print(open({str(running)!r}).read(), end="")
elif a[0] == "check" and a[1:] == ["claude"]:
    print(json.dumps({{"claude_image_claude": {{"ok": True, "detail": "pinned"}}, "claude_auth": {{"ok": True, "detail": "logged in"}}}}))
elif a[0] == "check":
    print(json.dumps({{"image_codex": {{"ok": True, "detail": "pinned"}}, "egress_blocked": {{"ok": True, "detail": "all blocked"}}}}))
''')
    conf = tmp_path / "worker.conf"
    conf.write_text("DOCKER=/usr/bin/docker\n")
    return {"sudo": sudo, "helper": helper, "conf": conf, "log": log, "running": running}


def linux(make_cfg, stub, **kw):
    return make_cfg(isolation="linux-container", container_sudo=stub["sudo"], container_helper=stub["helper"],
                    container_helper_conf=stub["conf"], **kw)


def test_linux_argv_uses_only_the_helper_and_container_paths(make_cfg, stub, tmp_path):
    cfg = linux(make_cfg, stub, worker="codex")
    ws = tmp_path / "data" / "tasks" / "task_0123456789abcdef0123"
    argv, env, policy = sandboxed_command(cfg, ws)
    assert argv[:6] == [str(stub["sudo"]), "-n", str(stub["helper"]), "run", ws.name, "codex"]
    inner = argv[argv.index("--") + 1:]
    assert inner[:2] == ["/usr/local/bin/codex", "exec"]
    assert inner[inner.index("--cd") + 1] == "/work"
    assert inner[inner.index("--output-last-message") + 1] == "/work/out/last_message.json"
    assert str(tmp_path) not in " ".join(inner)  # no host paths cross into the container
    assert env == {"PATH": "/usr/bin:/bin"}
    p = json.loads(policy)
    assert p["helper_sha256"] != "unreadable" and p["helper_conf_sha256"] != "unreadable"
    with pytest.raises(ValueError):
        sandboxed_command(cfg, tmp_path / "data" / "tasks" / "../../etc")


def test_linux_config_rules(make_cfg, stub):
    with pytest.raises(ConfigError, match="isolation"):
        make_cfg(isolation="vm")
    linux(make_cfg, stub, worker="codex")  # no Mac codex_bin/home needed: the helper owns them
    linux(make_cfg, stub, claude_backend="claude")  # nor a Mac claude bin/config dir: same reason
    with pytest.raises(ConfigError, match="config_dir"):
        make_cfg(claude_backend="claude", claude_bin=Path("/opt/claude"))  # the Mac sandbox still needs both


def test_linux_claude_argv_runs_the_container_cli_without_host_paths(make_cfg, stub, tmp_path):
    cfg = linux(make_cfg, stub, claude_backend="claude", claude_model="claude-sonnet-5-5", claude_max_budget_usd=0.5)
    ws = tmp_path / "data" / "tasks" / "task_0123456789abcdef0123"
    argv, env, policy = sandboxed_command(cfg, ws, "claude")
    assert argv[:6] == [str(stub["sudo"]), "-n", str(stub["helper"]), "run", ws.name, "claude"]
    inner = argv[argv.index("--") + 1:]
    assert inner[:2] == ["/usr/local/bin/claude", "-p"]
    assert inner[inner.index("--tools") + 1] == "" and "--safe-mode" in inner and "--restricted" in inner
    assert inner[inner.index("--model") + 1] == "claude-sonnet-5-5"
    assert inner[inner.index("--max-budget-usd") + 1] == "0.50"
    assert str(tmp_path) not in " ".join(inner) and env == {"PATH": "/usr/bin:/bin"}
    assert json.loads(policy)["inner_argv"] == inner
    # The fake Claude backend goes to the claude-fake image; Codex tasks keep their own backend.
    fake = linux(make_cfg, stub, claude_backend="fake")
    a = sandboxed_command(fake, ws, "claude")[0]
    assert a[5] == "claude-fake" and a[a.index("--") + 1:][:3] == ["/usr/bin/python3", "-I", "/opt/relay-fake/fake_claude.py"]
    assert sandboxed_command(fake, ws, "codex")[0][5] == "fake"
    with pytest.raises(ValueError, match="not enabled"):
        sandboxed_command(linux(make_cfg, stub), ws, "claude")


async def test_linux_fake_claude_run_succeeds_and_kills_the_container(make_svc, stub):
    svc = make_svc(isolation="linux-container", container_sudo=stub["sudo"], container_helper=stub["helper"],
                   container_helper_conf=stub["conf"], claude_backend="fake")
    tid = submit(svc, worker="claude")
    m = svc.inspect_context(tid, "test")
    assert m["ready"], m["manifest"]["problems"]
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    await svc.wait(job["job_id"], "test")
    res = svc.get_result(job["job_id"], "test")
    assert res["state"] == "succeeded", res
    calls = stub["log"].read_text().splitlines()
    assert any(c.startswith(f"run {tid} claude-fake -- /usr/bin/python3 -I /opt/relay-fake/fake_claude.py") for c in calls)
    assert calls[-1] == f"kill {tid}"


def test_linux_readiness_checks_only_the_enabled_families(make_cfg, stub):
    r = readiness(linux(make_cfg, stub, claude_backend="fake"))  # a Claude config: worker = "fake"
    assert "container_claude_auth" in r["checks"] and "container_image_codex" not in r["checks"]
    assert stub["log"].read_text().splitlines()[0] == "check claude"
    stub["log"].write_text("")
    r = readiness(linux(make_cfg, stub, worker="codex", claude_backend="claude"))
    assert "container_image_codex" in r["checks"] and "container_claude_auth" in r["checks"]


async def test_linux_run_succeeds_and_always_kills_the_container(make_svc, stub):
    svc = make_svc(**{"isolation": "linux-container", "container_sudo": stub["sudo"],
                      "container_helper": stub["helper"], "container_helper_conf": stub["conf"]})
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    assert m["ready"], m["manifest"]["problems"]
    assert m["manifest"]["isolation"]["mechanism"].startswith("linux container")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    await svc.wait(job["job_id"], "test")
    res = svc.get_result(job["job_id"], "test")
    assert res["state"] == "succeeded", res
    calls = stub["log"].read_text().splitlines()
    assert calls[0].startswith(f"list") and any(c.startswith(f"run {tid} fake -- ") for c in calls)
    assert calls[-1] == f"kill {tid}"


async def test_linux_cancel_kills_the_container(make_svc, stub):
    svc = make_svc(fake_mode="hang", isolation="linux-container", container_sudo=stub["sudo"],
                   container_helper=stub["helper"], container_helper_conf=stub["conf"])
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    await asyncio.sleep(0.5)
    out = await svc.cancel_job(job["job_id"], "test")
    assert out["state"] == "cancelled"
    assert f"kill {tid}" in stub["log"].read_text().splitlines()


async def test_linux_running_container_blocks_new_starts(make_svc, stub):
    svc = make_svc(isolation="linux-container", container_sudo=stub["sudo"],
                   container_helper=stub["helper"], container_helper_conf=stub["conf"])
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    stub["running"].write_text("task_ffffffffffffffffffff\n")
    with pytest.raises(RelayError, match="may still be running"):
        await svc.start_job(tid, m["manifest_hash"], "test")
    r = readiness(svc.cfg)
    assert not r["checks"]["orphan_workers"]["ok"]


def test_linux_readiness_uses_helper_checks_and_requires_root_ownership(make_cfg, stub):
    r = readiness(linux(make_cfg, stub))
    assert r["checks"]["container_image_codex"]["ok"] and r["checks"]["container_egress_blocked"]["ok"]
    # The stub files belong to this (non-root) user, so they fail the ownership check: never ready.
    assert not r["checks"]["container_helper_file"]["ok"] and not r["ready"]


# --- the real helper with a stub docker -------------------------------------------------------

@pytest.fixture
def helper_env(tmp_path):
    uid, gid = os.getuid(), os.getgid()
    data = tmp_path / "data"
    cred = tmp_path / "cred"
    task = "task_0123456789abcdef0123"
    (data / "tasks" / task / "out").mkdir(parents=True)
    for d in (data, data / "tasks", data / "tasks" / task, data / "tasks" / task / "out"):
        d.chmod(0o700)
    cred.mkdir(mode=0o700)
    ccred = tmp_path / "claude-cred"
    ccred.mkdir(mode=0o700)
    (cred / "auth.json").write_text("{}")
    (cred / "auth.json").chmod(0o600)
    log = tmp_path / "docker.log"
    docker = _exe(tmp_path / "docker", f'''#!/bin/sh
printf '%s\\n' "$@" > {log}
case "$1" in
  image) echo "sha256:{'a' * 64}" ;;
  ps) echo {task} ;;
esac
''')
    conf = tmp_path / "worker.conf"
    conf.write_text(f"""# test config
DOCKER={docker}
DATA_DIR={data}
CRED_DIR={cred}
CRED_MODE=ro
IMAGE_CODEX=metricer-relay-worker:codex-test
IMAGE_CODEX_ID=sha256:{'a' * 64}
IMAGE_FAKE=metricer-relay-worker:fake
IMAGE_FAKE_ID=sha256:{'a' * 64}
NETWORK=relay-worker
RUN_UID={uid}
RUN_GID={gid}
MEMORY=1536m
CPUS=1.0
PIDS=256
CLAUDE_CRED_DIR={ccred}
IMAGE_CLAUDE=metricer-relay-worker:claude-test
IMAGE_CLAUDE_ID=sha256:{'a' * 64}
IMAGE_CLAUDE_FAKE=metricer-relay-worker:claude-fake
IMAGE_CLAUDE_FAKE_ID=sha256:{'a' * 64}
""")

    def run(*args, env_extra=None, conf_path=conf):
        env = {"PATH": "/usr/bin:/bin", "RELAY_WORKER_CONF": str(conf_path), **(env_extra or {})}
        r = subprocess.run(["/bin/bash", str(HELPER), *args], capture_output=True, text=True, env=env)
        return r, (log.read_text().splitlines() if log.exists() else [])

    return {"run": run, "task": task, "data": data, "cred": cred, "ccred": ccred, "conf": conf, "log": log}


def test_helper_builds_the_hardened_docker_command(helper_env):
    h = helper_env
    r, argv = h["run"]("run", h["task"], "codex", "--", "/usr/local/bin/codex", "exec", "--json", "-")
    assert r.returncode == 0, r.stderr
    joined = " ".join(argv)
    for flag in ("--rm", "-i", "--init", "--read-only", "--cap-drop", "ALL", "no-new-privileges=true",
                 "--network", "relay-worker", "--pids-limit", "--memory", "--memory-swap"):
        assert flag in argv, flag
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    ws = h["data"] / "tasks" / h["task"]
    assert mounts == [f"type=bind,src={ws},dst=/work,readonly", f"type=bind,src={ws}/out,dst=/work/out",
                      f"type=bind,src={h['cred']}/auth.json,dst=/codex-home/auth.json,readonly"]
    tmpfs = [argv[i + 1].split(":")[0] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert tmpfs == ["/tmp", "/codex-home"]
    assert "/claude-home" not in joined and "CLAUDE_CONFIG_DIR=/claude-home" not in argv
    for forbidden in ("--privileged", "docker.sock", "/etc/ssl", "--network=host", "host", "--pid", "--ipc",
                      "-v", "--volume", "--cap-add", "seccomp=unconfined", "apparmor=unconfined"):
        assert forbidden not in argv, forbidden
    assert "/etc/ssl" not in joined
    # The pinned image id is what runs, followed by the worker argv unchanged.
    i = argv.index(f"sha256:{'a' * 64}")
    assert argv[i + 1:] == ["/usr/local/bin/codex", "exec", "--json", "-"]


def test_helper_rw_credentials_mount_the_dedicated_folder(helper_env):
    h = helper_env
    h["conf"].write_text(h["conf"].read_text().replace("CRED_MODE=ro", "CRED_MODE=rw"))
    r, argv = h["run"]("run", h["task"], "codex", "--", "/usr/local/bin/codex", "exec")
    assert r.returncode == 0, r.stderr
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert mounts[-1] == f"type=bind,src={h['cred']},dst=/codex-home"


@pytest.mark.parametrize("backend,inner", [
    ("claude", ["/usr/local/bin/claude", "-p", "--tools", ""]),
    ("claude-fake", ["/usr/bin/python3", "-I", "/opt/relay-fake/fake_claude.py", "--mode", "success"]),
])
def test_helper_claude_family_gets_only_its_own_login(helper_env, backend, inner):
    h = helper_env
    r, argv = h["run"]("run", h["task"], backend, "--", *inner)
    assert r.returncode == 0, r.stderr
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    ws = h["data"] / "tasks" / h["task"]
    assert mounts == [f"type=bind,src={ws},dst=/work,readonly", f"type=bind,src={ws}/out,dst=/work/out",
                      f"type=bind,src={h['ccred']},dst=/claude-home"]
    envs = [argv[i + 1] for i, a in enumerate(argv) if a == "--env"]
    assert "CLAUDE_CONFIG_DIR=/claude-home" in envs and "DISABLE_AUTOUPDATER=1" in envs
    assert not any("CODEX_HOME" in e for e in envs) and "/codex-home" not in " ".join(argv)
    for flag in ("--read-only", "--cap-drop", "no-new-privileges=true", "--init"):
        assert flag in argv, flag
    i = argv.index(f"sha256:{'a' * 64}")
    assert argv[i + 1:] == inner


def test_helper_refuses_claude_without_its_dedicated_login(helper_env, tmp_path):
    h = helper_env
    ok = ("run", h["task"], "claude", "--", "/usr/local/bin/claude", "-p")
    h["ccred"].chmod(0o777)  # writable by others
    assert "dedicated credentials" in h["run"](*ok)[0].stderr
    h["ccred"].chmod(0o700)
    real = tmp_path / "elsewhere"
    h["ccred"].rename(real)
    h["ccred"].symlink_to(real)  # a symlinked login folder
    assert "dedicated credentials" in h["run"](*ok)[0].stderr
    h["ccred"].unlink()
    real.rename(h["ccred"])
    no_claude = tmp_path / "noclaude.conf"
    no_claude.write_text("\n".join(l for l in h["conf"].read_text().splitlines() if "CLAUDE" not in l) + "\n")
    assert "dedicated credentials" in h["run"](*ok, conf_path=no_claude)[0].stderr
    # The Codex family is unaffected by the Claude keys being absent.
    assert h["run"]("run", h["task"], "codex", "--", "/usr/local/bin/codex", conf_path=no_claude)[0].returncode == 0


@pytest.mark.parametrize("args,needle", [
    (("run", "task_../../../etc", "codex", "--", "/usr/local/bin/codex"), "invalid task id"),
    (("run", "task_0123456789abcdef0123", "codex", "--", "/bin/sh", "-c", "id"), "must start with /usr/local/bin/codex"),
    (("run", "task_0123456789abcdef0123", "fake", "--", "/usr/bin/python3", "-I", "/tmp/x.py"), "fake argv"),
    (("run", "task_0123456789abcdef0123", "bash", "--", "/bin/bash"), "unknown backend"),
    (("run", "task_0123456789abcdef0123", "claude", "--", "/bin/sh", "-c", "id"), "must start with /usr/local/bin/claude"),
    (("run", "task_0123456789abcdef0123", "claude-fake", "--", "/usr/bin/python3", "-I", "/opt/relay-fake/fake_codex.py"), "claude-fake argv"),
    (("login", "claude"), "not through sudo"),
    (("check", "gemini"), "usage: check"),
    (("run", "task_aaaaaaaaaaaaaaaaaaaa", "codex", "--", "/usr/local/bin/codex"), "task folder"),
    (("kill", "../x"), "usage: kill"),
    (("login", "api-key"), "not through sudo"),  # tests run as a normal user: refused (root only)
    (("rm", "-rf"), "usage"),
])
def test_helper_refuses_bad_requests(helper_env, args, needle):
    r, _ = helper_env["run"](*args)
    assert r.returncode != 0 and needle in r.stderr, r.stderr


def test_helper_refuses_unsafe_files_and_config(helper_env, tmp_path):
    h = helper_env
    ok = ("run", h["task"], "codex", "--", "/usr/local/bin/codex")
    (h["cred"] / "auth.json").chmod(0o644)  # readable by others
    assert "dedicated credentials" in h["run"](*ok)[0].stderr
    (h["cred"] / "auth.json").chmod(0o600)
    out = h["data"] / "tasks" / h["task"] / "out"
    out.rmdir()
    out.symlink_to(tmp_path)  # symlinked out folder
    assert "out folder" in h["run"](*ok)[0].stderr
    out.unlink()
    out.mkdir(mode=0o700)
    h["conf"].write_text(h["conf"].read_text().replace("sha256:" + "a" * 64 + "\nIMAGE_FAKE", "sha256:" + "b" * 64 + "\nIMAGE_FAKE", 1))
    assert "expected pinned" in h["run"](*ok)[0].stderr
    bad = tmp_path / "bad.conf"
    bad.write_text(h["conf"].read_text() + "EXTRA=1\n")
    assert "unknown config key" in h["run"](*ok, conf_path=bad)[0].stderr
    bad.write_text(h["conf"].read_text() + "DOCKER=/usr/bin/docker; rm -rf /\n")
    assert "bad config line" in h["run"](*ok, conf_path=bad)[0].stderr
    # Under sudo the test config override is ignored, so only /etc/metricer-relay/worker.conf counts.
    r, _ = h["run"](*ok, env_extra={"SUDO_USER": "relay"})
    assert "missing config /etc/metricer-relay/worker.conf" in r.stderr


def test_helper_kill_and_list(helper_env):
    h = helper_env
    r, argv = h["run"]("kill", h["task"])
    assert r.returncode == 0 and argv == ["rm", "-f", f"relay-{h['task']}"]  # last call; kill came first
    r, argv = h["run"]("list")
    assert r.stdout.strip() == h["task"] and "label=metricer-relay.worker=1" in argv
