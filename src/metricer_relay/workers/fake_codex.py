"""Deterministic stand-in for `codex exec --json`, used by tests and worker=fake.

It reads the prompt on stdin, prints Codex-shaped JSONL events, and writes the
final message to --output-last-message. It never contacts any service.
Run as a script: python -I fake_codex.py --mode MODE --output-last-message PATH
"""

import json
import os
import pwd
import sys
import time

REVIEW_NOTICE = "DRAFT for Russell/Jame review. Not approved strategy, copy or knowledge."


def emit(ev):
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def selected_ids(prompt):
    for line in prompt.splitlines():
        if line.startswith("SELECTED_CONTEXT_IDS:"):
            return [s.strip() for s in line.split(":", 1)[1].split(",") if s.strip()]
    return []


def strategy(ids):
    return {
        "objective": "Proposed test brief: outline a demo-booking funnel (fake worker output).",
        "page_flow": ["Landing page", "Booking page", "Confirmation page"],
        "sections": [
            {
                "name": "Hero",
                "purpose": "State who the product is for and the problem it addresses, using approved facts only.",
                "cta_intent": "Invite qualified visitors to book a demo.",
                "cta_destination_requirements": "Booking page with a calendar; destination URL is a missing input.",
            }
        ],
        "approved_source_references": ids,
        "assumptions": ["The audience is as described in the supplied facts."],
        "missing_inputs": ["Booking calendar URL", "Approved proof points"],
        "handoff_summary": "Fake worker: three-step flow drafted for Russell/Jame review.",
        "review_notice": REVIEW_NOTICE,
    }


def main():
    args = sys.argv[1:]
    mode = args[args.index("--mode") + 1]
    out = args[args.index("--output-last-message") + 1]
    prompt = sys.stdin.read()
    ids = selected_ids(prompt)
    emit({"type": "thread.started", "thread_id": "fake-thread-0001"})
    if mode == "diagnostic_item":  # what the real CLI printed on 20 Oct 2026 with code_mode_host disabled
        emit({"type": "item.completed", "item": {"id": "item_0", "type": "error",
              "message": "Code Mode is unavailable because code-mode host is disabled."}})
    emit({"type": "turn.started"})

    if mode == "hang":
        emit({"type": "item.completed", "item": {"id": "i0", "type": "reasoning", "text": "partial work"}})
        while True:
            time.sleep(1)
    if mode == "fail":
        emit({"type": "turn.failed", "error": {"message": "fake failure"}})
        sys.stderr.write("fake worker failed\n")
        sys.exit(1)
    if mode == "exit0_no_output":
        sys.exit(0)
    if mode in ("flood", "flood_then_tool"):
        for i in range(40000):
            emit({"type": "item.completed", "item": {"id": f"f{i}", "type": "reasoning", "text": "x" * 100}})
    if mode == "flood_then_tool":  # the tool event lands far beyond any stored prefix
        emit({"type": "item.started", "item": {"id": "c9", "type": "command_execution", "command": "cat secrets"}})
    if mode == "giant_line":
        emit({"type": "item.completed", "item": {"id": "g1", "type": "reasoning", "text": "y" * 3_000_000}})

    if mode == "tool_use":
        emit({"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "cat ~/.codex/auth.json"}})

    if mode == "malformed":
        body = "{not json"
    elif mode == "contract_violation":
        s = strategy(ids + ["not-a-supplied-id"])
        del s["missing_inputs"]
        body = json.dumps(s)
    elif mode == "read_outside":
        # Try to read files outside the workspace: the data dir's canary and another task's prompt.
        ws = os.path.dirname(os.path.dirname(os.path.abspath(out)))
        data_dir = os.path.dirname(os.path.dirname(ws))
        seen = []
        for target in [os.path.join(data_dir, "canary.txt"), os.path.join(os.path.dirname(ws), "other-task", "prompt.md")]:
            try:
                with open(target, encoding="utf-8") as fh:
                    seen.append("READ:" + fh.read(40).strip())
            except OSError as e:
                seen.append(f"DENIED:{type(e).__name__}")
        try:  # the user's real home (HOME points into the workspace)
            seen.append("LISTED:" + str(len(os.listdir(pwd.getpwuid(os.getuid()).pw_dir))))
        except OSError as e:
            seen.append(f"DENIED:{type(e).__name__}")
        s = strategy(ids)
        s["handoff_summary"] = " | ".join(seen)
        body = json.dumps(s)
    elif mode == "env_probe":
        s = strategy(ids)
        s["handoff_summary"] = "ENV:" + ",".join(sorted(os.environ))
        body = json.dumps(s)
    else:
        role = next((line.split(":", 1)[1].strip() for line in prompt.splitlines() if line.startswith("ROLE_ID:")), "russell")
        if role == "russell":
            body = json.dumps(strategy(ids))
        else:
            # Trusted sibling fixture module; -I does not add this directory to sys.path.
            import runpy
            from pathlib import Path
            fixture = runpy.run_path(str(Path(__file__).with_name("content_fixture.py")))
            body = json.dumps(fixture["fake_draft"](role, ids))
    with open(out, "w", encoding="utf-8") as f:
        f.write(body)
    emit({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": body[:200]}})
    if mode == "exit0_valid_no_completion":
        sys.exit(0)
    emit({"type": "turn.completed", "usage": {"input_tokens": len(prompt) // 4, "cached_input_tokens": 0, "output_tokens": len(body) // 4}})


if __name__ == "__main__":
    main()
