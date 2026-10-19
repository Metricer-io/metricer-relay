import hashlib
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from metricer_relay.config import Limits, RelayConfig
from metricer_relay.service import TaskService

FIXTURE = Path(__file__).resolve().parents[1] / "contexts" / "synthetic"
INSTR = "russell.instructions.synthetic"
FACTS = "facts.product-audience.synthetic"
INJECT = "ref.injection-sample.synthetic"
JP_ONLY = "jp.only.synthetic"
CANARIES = ("CANARY-7f3a9c-UNSELECTED", "CANARY-JP-ONLY-41b2")


@pytest.fixture
def ctx_root(tmp_path) -> Path:
    root = tmp_path / "contexts"
    shutil.copytree(FIXTURE, root)
    return root


@pytest.fixture
def make_cfg(tmp_path, ctx_root):
    def make(**kw) -> RelayConfig:
        limits = kw.pop("limits", Limits(timeout_s=20, cancel_grace_s=2))
        base = RelayConfig(data_dir=tmp_path / "data", context_root=ctx_root, worker="fake", limits=limits)
        return replace(base, **kw)

    return make


@pytest.fixture
async def make_svc(make_cfg):
    made: list[TaskService] = []

    def make(**kw) -> TaskService:
        s = TaskService(make_cfg(**kw))
        made.append(s)
        return s

    yield make
    for s in made:
        await s.aclose()


def submit(svc: TaskService, key: str = "test-key-0001", ids=(INSTR, FACTS), **kw) -> str:
    args = dict(relay_opt_in=True, role_id="russell", worker="codex",
                objective="Proposed test brief: outline a demo-booking funnel.",
                context_ids=list(ids), output_contract="russell_strategy_v1",
                idempotency_key=key, caller="test")
    args.update(kw)
    return svc.submit_task(**args)["task_id"]


async def run_to_end(svc: TaskService, key: str = "test-key-0001", ids=(INSTR, FACTS)) -> dict:
    tid = submit(svc, key, ids)
    m = svc.inspect_context(tid, "test")
    assert m["ready"], m["manifest"]["problems"]
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    await svc.wait(job["job_id"], "test")
    return svc.get_result(job["job_id"], "test")


def rehash(root: Path, rel: str) -> None:
    """Re-approve a changed file: update its sha256 in registry.toml."""
    reg = root / "registry.toml"
    digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
    text = reg.read_text()
    pattern = re.compile(r'(path = "' + re.escape(rel) + r'"\n(?:.*\n)*?sha256 = ")[0-9a-f]{64}')
    reg.write_text(pattern.sub(lambda m: m.group(1) + digest, text, count=1))


def all_text_under(path: Path) -> str:
    out = []
    for p in path.rglob("*"):
        if p.is_file():
            out.append(p.read_bytes().decode("utf-8", "replace"))
    return "\n".join(out)
