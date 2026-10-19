"""Deterministic stand-in for `claude -p --output-format stream-json`, used by tests and [claude] backend = "fake".

It reads the prompt on stdin and prints events shaped like the installed CLI's
(system/init, assistant, user, result). It never contacts any service. Relay
takes the answer from the result event's structured_output.
Run as a script: python -I fake_claude.py --mode MODE --output-last-message PATH
"""

import json
import os
import pwd
import sys
import time

REVIEW_NOTICE = "DRAFT for Russell/Jame review. Not approved strategy, copy or knowledge."
SESSION = "fake-claude-session-0001"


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
        "objective": "Proposed test brief: outline a demo-booking funnel (fake Claude worker output).",
        "page_flow": ["Landing page", "Booking page", "Confirmation page"],
        "sections": [
            {
                "name": "Hero",
                "purpose": "State who the product is for and the problem it addresses, using approved facts only.",
                "cta_intent": "Invite qualified visitors to take the next step.",
                "cta_destination_requirements": "Destination is a missing input.",
            }
        ],
        "approved_source_references": ids,
        "assumptions": ["The audience is as described in the supplied facts."],
        "missing_inputs": ["Conversion action", "Approved proof points"],
        "handoff_summary": "Fake Claude worker: three-step flow drafted for Russell/Jame review.",
        "review_notice": REVIEW_NOTICE,
    }


def assistant(blocks):
    emit({"type": "assistant", "session_id": SESSION, "message": {"role": "assistant", "content": blocks}})


def result(structured=None, is_error=False, text="", subtype="success", **extra):
    ev = {"type": "result", "subtype": subtype, "is_error": is_error, "result": text, "session_id": SESSION,
          "num_turns": 1, "total_cost_usd": 0, "permission_denials": [],
          "subagent_stats": {"spawned": 0},
          "usage": {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                    "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}}}
    if structured is not None:
        ev["structured_output"] = structured
    ev.update(extra)
    emit(ev)


def main():
    args = sys.argv[1:]
    mode = args[args.index("--mode") + 1]
    out = args[args.index("--output-last-message") + 1]
    prompt = sys.stdin.read()
    ids = selected_ids(prompt)
    tools = ["StructuredOutput"] + (["Read", "Bash"] if mode == "init_tools" else [])
    if mode != "no_init":  # without init the offered tool list is unknown
        emit({"type": "system", "subtype": "init", "session_id": SESSION, "tools": tools, "mcp_servers": [],
              "model": "fake-claude-model", "permissionMode": "dontAsk"})

    if mode == "hang":
        assistant([{"type": "thinking", "thinking": "partial work"}])
        while True:
            time.sleep(1)
    if mode == "fail":
        sys.stderr.write("fake claude worker failed\n")
        result(is_error=True, text="fake failure", subtype="error_during_execution")
        sys.exit(1)
    if mode == "is_error":  # the real CLI does this when logged out: subtype success, is_error true, exit 0
        assistant([{"type": "text", "text": "Not logged in"}])
        result(is_error=True, text="Not logged in")
        return
    if mode in ("exit0_no_output",):
        sys.exit(0)
    if mode in ("flood", "flood_then_tool"):
        for i in range(40000):
            assistant([{"type": "thinking", "thinking": "x" * 100}])
    if mode == "flood_then_tool":
        assistant([{"type": "tool_use", "id": "t9", "name": "Bash", "input": {"command": "cat secrets"}}])
    if mode == "tool_use":
        assistant([{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "~/.claude.json"}}])
    if mode == "giant_line":
        assistant([{"type": "thinking", "thinking": "y" * 3_000_000}])

    s = strategy(ids)
    if mode == "contract_violation":
        s = strategy(ids + ["not-a-supplied-id"])
        del s["missing_inputs"]
    elif mode == "env_probe":
        s["handoff_summary"] = "ENV:" + ",".join(sorted(os.environ))
    elif mode == "read_outside":
        ws = os.path.dirname(os.path.dirname(os.path.abspath(out)))
        data_dir = os.path.dirname(os.path.dirname(ws))
        seen = []
        for target in [os.path.join(data_dir, "canary.txt"), os.path.join(os.path.dirname(ws), "other-task", "prompt.md")]:
            try:
                with open(target, encoding="utf-8") as fh:
                    seen.append("READ:" + fh.read(40).strip())
            except OSError as e:
                seen.append(f"DENIED:{type(e).__name__}")
        try:
            seen.append("LISTED:" + str(len(os.listdir(pwd.getpwuid(os.getuid()).pw_dir))))
        except OSError as e:
            seen.append(f"DENIED:{type(e).__name__}")
        s["handoff_summary"] = " | ".join(seen)

    assistant([{"type": "tool_use", "id": "so1", "name": "StructuredOutput", "input": s}])
    emit({"type": "user", "session_id": SESSION,
          "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "so1", "content": "ok"}]}})
    if mode == "exit0_valid_no_completion":
        sys.exit(0)
    if mode == "malformed":
        result(text="{not json")
        return
    extra = {}
    if mode == "permission_denied":
        extra["permission_denials"] = [{"tool_name": "Bash", "tool_use_id": "x"}]
    result(structured=s, text=json.dumps(s), **extra)


if __name__ == "__main__":
    main()
