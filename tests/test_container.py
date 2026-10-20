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


# --- integration profile (sudo caller relay-it: the internet-facing Grokbot endpoint) ---------

@pytest.fixture
def it_env(tmp_path):
    """Helper config with an integration profile owned by this test user; the main profile's
    RUN_UID is another uid, so main folders and logins are never usable from relay-it."""
    uid, gid = os.getuid(), os.getgid()
    main, it = tmp_path / "main", tmp_path / "it"
    task = "task_0123456789abcdef0123"
    for root in (main, it):
        (root / "tasks" / task / "out").mkdir(parents=True)
        for d in (root, root / "tasks", root / "tasks" / task, root / "tasks" / task / "out"):
            d.chmod(0o700)
    log = tmp_path / "docker.log"
    labels = tmp_path / "labels"  # "<task> <profile>" lines the stub reports for inspect/ps
    labels.write_text(f"task_aaaaaaaaaaaaaaaaaaaa main\n{task} it\n")
    docker = _exe(tmp_path / "docker", f'''#!/bin/bash
printf '%s\\n' "$@" >> {log}
case "$1" in
  image) echo "sha256:{'a' * 64}" ;;
  inspect) t=${{@: -1}}; t=${{t#relay-}}; awk -v t="$t" '$1==t{{print $2}}' {labels} ;;
  ps) if [[ "$*" == *"-q"* ]]; then n=${{@: -1}}; n=${{n#name=^relay-}}; n=${{n%$}}; grep -q "^$n " {labels} && echo cid; 
      else while read -r t p; do echo "$p $t"; done < {labels}; fi ;;
esac
''')
    conf = tmp_path / "worker.conf"
    conf.write_text(f"""DOCKER={docker}
DATA_DIR={main}
CRED_DIR={tmp_path}/cred
CRED_MODE=rw
IMAGE_CODEX=c
IMAGE_CODEX_ID=sha256:{'a' * 64}
IMAGE_FAKE=f
IMAGE_FAKE_ID=sha256:{'a' * 64}
NETWORK=relay-worker
RUN_UID=4242
RUN_GID=4242
MEMORY=1536m
CPUS=1.0
PIDS=256
CLAUDE_CRED_DIR={tmp_path}/ccred
IMAGE_CLAUDE_FAKE=cf
IMAGE_CLAUDE_FAKE_ID=sha256:{'a' * 64}
IT_SUDO_USER=relay-it
IT_DATA_DIR={it}
IT_UID={uid}
IT_GID={gid}
""")

    def run(*args, caller="relay-it"):
        log.write_text("")
        env = {"PATH": "/usr/bin:/bin", "RELAY_WORKER_CONF": str(conf), "RELAY_TEST_SUDO_USER": caller}
        r = subprocess.run(["/bin/bash", str(HELPER), *args], capture_output=True, text=True, env=env)
        return r, log.read_text().splitlines()

    return {"run": run, "task": task, "it": it, "main": main, "uid": uid, "gid": gid, "conf": conf}


def test_integration_profile_runs_fake_workers_without_credentials(it_env):
    h = it_env
    r, argv = h["run"]("run", h["task"], "fake", "--", "/usr/bin/python3", "-I", "/opt/relay-fake/fake_codex.py")
    assert r.returncode == 0, r.stderr
    run = argv[argv.index("run"):]
    assert run[run.index("--user") + 1] == f"{h['uid']}:{h['gid']}"
    mounts = [run[i + 1] for i, a in enumerate(run) if a == "--mount"]
    ws = h["it"] / "tasks" / h["task"]
    assert mounts == [f"type=bind,src={ws},dst=/work,readonly", f"type=bind,src={ws}/out,dst=/work/out"]
    joined = " ".join(run)
    assert "codex-home" not in joined and "claude-home" not in joined and "CODEX_HOME" not in joined
    assert "metricer-relay.profile=it" in run and str(h["main"]) not in joined
    # The fake workers make no network calls: integration containers get no network at all.
    assert run[run.index("--network") + 1] == "none" and run.count("--network") == 1
    r, argv = h["run"]("run", h["task"], "claude-fake", "--", "/usr/bin/python3", "-I", "/opt/relay-fake/fake_claude.py")
    assert r.returncode == 0, r.stderr
    assert argv[argv.index("--network") + 1] == "none"


@pytest.mark.parametrize("backend,argv0", [("codex", "/usr/local/bin/codex"), ("claude", "/usr/local/bin/claude")])
def test_integration_profile_refuses_real_workers(it_env, backend, argv0):
    r, argv = it_env["run"]("run", it_env["task"], backend, "--", argv0)
    assert r.returncode != 0 and "only the fake workers" in r.stderr
    assert "run" not in argv  # docker never started


def test_integration_profile_uses_only_its_own_folders_and_containers(it_env):
    h = it_env
    other = "task_bbbbbbbbbbbbbbbbbbbb"
    (h["main"] / "tasks" / other / "out").mkdir(parents=True)
    r, _ = h["run"]("run", other, "fake", "--", "/usr/bin/python3", "-I", "/opt/relay-fake/fake_codex.py")
    assert r.returncode != 0 and "task folder" in r.stderr  # a main-profile task is not visible to relay-it
    r, _ = h["run"]("list")
    assert r.stdout.split() == [h["task"]]
    r, _ = h["run"]("list", caller="relay")
    assert r.stdout.split() == ["task_aaaaaaaaaaaaaaaaaaaa"]
    r, argv = h["run"]("kill", "task_aaaaaaaaaaaaaaaaaaaa")
    assert r.returncode != 0 and "another profile" in r.stderr and "kill" not in argv
    r, argv = h["run"]("kill", h["task"])
    assert r.returncode == 0 and "kill" in argv
    r, argv = h["run"]("kill", h["task"], caller="relay")
    assert r.returncode != 0 and "another profile" in r.stderr and "kill" not in argv


def test_network_probe_requires_blocked_https_and_loopback_only_for_integration(tmp_path):
    # Exercise the actual shell probe decision against reachable/blocked HTTPS and interfaces.
    helper = HELPER.read_text()
    start = helper.index('h=${ALLOWED%:*}; p=${ALLOWED##*:}\nif ')
    end = helper.index("\n'\n", start)
    probe = helper[start:end]
    for policy, reachable, interfaces, expected_https, expected_none in [
        ("none", "blocked", "lo", "ok", "ok"),
        ("none", "open", "lo", "fail", "ok"),
        ("none", "blocked", "eth0\nlo", "ok", "fail"),
        ("none", "blocked", "", "ok", "fail"),
        ("https", "open", "eth0\nlo", "ok", None),
        ("https", "blocked", "eth0\nlo", "fail", None),
    ]:
        env = {"NETWORK_POLICY": policy, "REACHABLE": reachable, "INTERFACES": interfaces,
               "ALLOWED": "api.anthropic.com:443"}
        script = 't() { echo "$REACHABLE"; }; ls() { printf "%s\\n" "$INTERFACES"; };\n' + probe
        r = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, check=True)
        assert f"egress_https {expected_https} " in r.stdout
        if expected_none is not None:
            assert f"network_none {expected_none} " in r.stdout
        else:
            assert "network_none" not in r.stdout


def test_proxy_probe_requires_no_direct_route_and_mode_matched_proxy_answers():
    # Real-worker egress (EGRESS_MODE log|enforce): direct HTTPS blocked, provider via the proxy,
    # an unlisted host refused only when enforcing.
    helper = HELPER.read_text()
    start = helper.index('h=${ALLOWED%:*}; p=${ALLOWED##*:}\nif ')
    probe = helper[start:helper.index("\n'\n", start)]
    for mode, direct, allowed, unlisted, want in [
        ("enforce", "blocked", "200", "403", {"egress_https": "ok", "egress_proxy_allowed": "ok", "egress_proxy_unlisted": "ok"}),
        ("log", "blocked", "200", "200", {"egress_https": "ok", "egress_proxy_allowed": "ok", "egress_proxy_unlisted": "ok"}),
        ("enforce", "open", "200", "403", {"egress_https": "fail"}),
        ("enforce", "blocked", "none", "403", {"egress_proxy_allowed": "fail"}),
        ("enforce", "blocked", "200", "200", {"egress_proxy_unlisted": "fail"}),
        ("log", "blocked", "200", "403", {"egress_proxy_unlisted": "fail"}),
    ]:
        env = {"NETWORK_POLICY": "proxy", "PROXY": "relay-egress-claude", "EGRESS_MODE": mode, "REACHABLE": direct,
               "ALLOWED": "api.anthropic.com:443", "A": allowed, "U": unlisted}
        script = ('t() { echo "$REACHABLE"; }; '
                  'pc() { [ "$1" = "$ALLOWED" ] && echo "$A" || echo "$U"; };\n' + probe)
        out = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout
        for name, verdict in want.items():
            assert f"{name} {verdict} " in out, (mode, name, out)
        assert "network_none" not in out


# --- provider-only egress (main profile, EGRESS_MODE=log|enforce) ---------------------------------

PROXY_ID = "sha256:" + "e" * 64
EGRESS_CONF = f"EGRESS_MODE={{mode}}\nIMAGE_EGRESS_PROXY=metricer-relay-worker:egress-proxy\nIMAGE_EGRESS_PROXY_ID={PROXY_ID}\n" \
              "EGRESS_ALLOW_CODEX=chatgpt.com\nEGRESS_ALLOW_CLAUDE=api.anthropic.com\n"


@pytest.fixture
def egress_env(helper_env, tmp_path):
    """helper_env plus a docker stub that reports the egress network and proxy state from files."""
    h = helper_env
    state = tmp_path / "egress"
    state.mkdir()
    log = h["log"]
    docker = _exe(tmp_path / "docker", f'''#!/bin/bash
printf '%s\\n' "$@" > {log}
case "$1" in
  image) echo "sha256:{'a' * 64}" ;;
  network) [[ -f {state}/net-${{3}} ]] && cat {state}/net-${{3}} || exit 1 ;;
  inspect) n=${{@: -1}}; [[ -f {state}/ctr-$n ]] && cat {state}/ctr-$n || exit 1 ;;
  ps) echo {h["task"]} ;;
esac
''')

    def ready(fam, internal="true", running="true", image=PROXY_ID, label=None):
        (state / f"net-relay-egress-net-{fam}").write_text(internal + "\n")
        (state / f"ctr-relay-egress-{fam}").write_text(f"{running} {image} {label or fam}\n")

    def conf(mode, extra=""):
        h["conf"].write_text(h["conf"].read_text().split("EGRESS_MODE=")[0] + EGRESS_CONF.format(mode=mode) + extra)

    return {**h, "ready": ready, "conf_mode": conf, "state": state}


def _env_of(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--env"]


def test_egress_off_keeps_the_direct_bridge_and_no_proxy(egress_env):
    h = egress_env
    h["conf_mode"]("off")
    r, argv = h["run"]("run", h["task"], "codex", "--", "/usr/local/bin/codex")
    assert r.returncode == 0, r.stderr
    assert argv[argv.index("--network") + 1] == "relay-worker"
    assert not any("PROXY" in e.upper() for e in _env_of(argv))


@pytest.mark.parametrize("mode", ["log", "enforce"])
@pytest.mark.parametrize("backend,argv0,fam", [("codex", "/usr/local/bin/codex", "codex"),
                                               ("claude", "/usr/local/bin/claude", "claude")])
def test_egress_puts_real_workers_on_the_internal_network_behind_their_proxy(egress_env, mode, backend, argv0, fam):
    h = egress_env
    h["conf_mode"](mode)
    h["ready"]("codex")
    h["ready"]("claude")
    r, argv = h["run"]("run", h["task"], backend, "--", argv0)
    assert r.returncode == 0, r.stderr
    assert argv[argv.index("--network") + 1] == f"relay-egress-net-{fam}" and argv.count("--network") == 1
    env = _env_of(argv)
    proxy = f"http://relay-egress-{fam}:3128"
    assert f"HTTPS_PROXY={proxy}" in env and f"https_proxy={proxy}" in env
    assert "NO_PROXY=" in env and "no_proxy=" in env
    assert not any(e.startswith(("HTTP_PROXY", "http_proxy", "ALL_PROXY")) for e in env)


@pytest.mark.parametrize("broken", [
    {"internal": "false"}, {"running": "false"}, {"image": "sha256:" + "f" * 64}, {"label": "claude"}, "missing"])
def test_egress_refuses_to_run_without_a_ready_pinned_proxy(egress_env, broken):
    h = egress_env
    h["conf_mode"]("enforce")
    if broken != "missing":
        h["ready"]("codex", **broken)
    r, argv = h["run"]("run", h["task"], "codex", "--", "/usr/local/bin/codex")
    assert r.returncode != 0 and "egress proxy for codex" in r.stderr
    assert "run" not in argv  # docker run never invoked


@pytest.mark.parametrize("extra,needle", [
    ("", None),
    ("EGRESS_MODE=bogus\n", "must be off, log or enforce"),
    ("EGRESS_ALLOW_CODEX=*.openai.com\n", "bad config line"),
])
def test_egress_config_is_validated(egress_env, tmp_path, extra, needle):
    h = egress_env
    base = h["conf"].read_text().split("EGRESS_MODE=")[0]
    ok = ("run", h["task"], "codex", "--", "/usr/local/bin/codex")
    if needle is None:  # enforce without allowlists, and log/enforce without the pinned proxy image
        h["conf"].write_text(base + "EGRESS_MODE=enforce\nIMAGE_EGRESS_PROXY=p\nIMAGE_EGRESS_PROXY_ID=" + PROXY_ID + "\n")
        assert "needs EGRESS_ALLOW_CODEX and EGRESS_ALLOW_CLAUDE" in h["run"](*ok)[0].stderr
        h["conf"].write_text(base + "EGRESS_MODE=log\n")
        assert "needs IMAGE_EGRESS_PROXY and its pinned ID" in h["run"](*ok)[0].stderr
        return
    h["conf"].write_text(base + EGRESS_CONF.format(mode="enforce") + extra)
    assert needle in h["run"](*ok)[0].stderr


def test_egress_command_is_root_only_and_never_through_sudo(egress_env):
    h = egress_env
    h["conf_mode"]("log")
    for sub in ("up", "down", "status"):
        r, _ = h["run"]("egress", sub)
        assert r.returncode != 0 and "directly as root" in r.stderr


def test_integration_profile_stays_without_network_when_egress_is_on(it_env):
    h = it_env
    h["conf"].write_text(h["conf"].read_text() + EGRESS_CONF.format(mode="enforce"))
    r, argv = h["run"]("run", h["task"], "fake", "--", "/usr/bin/python3", "-I", "/opt/relay-fake/fake_codex.py")
    assert r.returncode == 0, r.stderr
    run = argv[argv.index("run"):]
    assert run[run.index("--network") + 1] == "none" and run.count("--network") == 1
    assert not any("PROXY" in e for e in _env_of(run))
