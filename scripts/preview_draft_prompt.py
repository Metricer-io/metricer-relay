"""Show the exact prompt an unapproved package WOULD send once approved. Never runs anything.

    .venv/bin/python scripts/preview_draft_prompt.py --context-root contexts/russell-v1 \
        --ids russell-role,ctx-voice,ctx-product,... --objective "..." --out-dir <dir>

The package is copied to a temporary folder and every label is set to approved there, so the
prompt matches what approval would produce. The real package is not modified. No task, job or
database row is created. The real gating result (with the real limits) is reported alongside.
"""

import argparse
import json
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from metricer_relay.config import Limits, RelayConfig
from metricer_relay.snapshot import build_snapshot
from metricer_relay.workers import sandboxed_command

TASK_ID = "task_PREVIEW_NOT_RUNNABLE"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--context-root", type=Path, required=True)
    ap.add_argument("--ids", required=True, help="comma-separated context ids, in prompt order")
    ap.add_argument("--objective", required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--codex-bin", type=Path, default=Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"))
    ap.add_argument("--codex-home", type=Path, default=Path.home() / ".metricer-relay" / "codex-home")
    a = ap.parse_args()

    task = {"id": TASK_ID, "role_id": "russell", "worker": "codex", "objective": a.objective.strip(),
            "context_ids": [i.strip() for i in a.ids.split(",") if i.strip()]}
    base = RelayConfig(data_dir=a.data_dir.resolve(), context_root=a.context_root.resolve(), worker="codex",
                       codex_bin=a.codex_bin, codex_home=a.codex_home)
    ws = base.data_dir / "tasks" / TASK_ID

    def snap(cfg):
        argv, _, profile = sandboxed_command(cfg, ws)
        return build_snapshot(cfg, task, argv, profile)

    actual = snap(base)  # the package as it really is: expected to be blocked

    with tempfile.TemporaryDirectory() as tmp:
        sim_root = Path(tmp) / "pkg"
        shutil.copytree(base.context_root, sim_root)
        reg = sim_root / "registry.toml"
        text = re.sub(r'approval = "\w+"', 'approval = "approved"', reg.read_text())
        text = re.sub(r'^status = "\w+"', 'status = "approved"', text, flags=re.M)
        reg.write_text(text)
        # Size is reported against the real limit below; the preview itself is not cut short.
        sim = snap(replace(base, context_root=sim_root, limits=Limits(max_context_chars=10**9)))

    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "prompt-preview.md").write_text(sim.prompt, encoding="utf-8")
    m = dict(sim.manifest)
    m.pop("prompt_preview", None)
    m["PREVIEW"] = "simulated approval in a temporary copy; NOT runnable; real package unchanged"
    (a.out_dir / "manifest-preview.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {
        "preview_prompt_chars": len(sim.prompt),
        "preview_prompt_sha256": sim.manifest["prompt_sha256"],
        "context_chars": sim.manifest["context_chars"],
        "real_limit": base.limits.max_context_chars,
        "over_limit_by": max(0, sim.manifest["context_chars"] - base.limits.max_context_chars),
        "preview_problems_other_than_size": [p for p in sim.manifest["problems"] if "limit is" not in p],
        "contexts": [{k: c.get(k) for k in ("id", "type", "placement", "chars", "sha256")} for c in sim.manifest["contexts"]],
        "actual_package_blocked": actual.blocked,
        "actual_package_problems": actual.manifest["problems"],
    }
    (a.out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
