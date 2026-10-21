"""Deterministic stand-in for `claude -p --output-format stream-json`, used by tests and [claude] backend = "fake".

It reads the prompt on stdin and prints events shaped like the installed CLI's
(system/init, assistant, user, result). It never contacts any service. Relay
takes the answer from the result event's structured_output.
Run as a script: python -I fake_claude.py --mode MODE --output-last-message PATH
Gusten's post-worker preview stand-in (Relay's own step, cwd = task folder):
python -I fake_claude.py --build-preview --mode MODE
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


CONTENT_NOTICE = "DRAFT for Jame review. Not approved for publishing."
GUSTEN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Synthetic funnel preview</title><link rel="stylesheet" href="styles.css"></head>
<body><section id="hero"><h1>Synthetic headline</h1><p>Synthetic supporting paragraph.</p>
<a class="button" href="#booking">Book a demo</a></section>
<section id="booking"><form id="demo-form"><input name="name" required><input name="email" type="email" required>
<button type="submit">Request demo</button></form></section></body></html>
"""
GUSTEN_CSS = "body{font-family:sans-serif;margin:0}.button,button{background:#1A73E8;color:#FFFFFF;padding:12px 20px}\n"


def png(width, height):
    """A blank PNG of the given size (stdlib only)."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\xff" * (width * 3) for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def gusten_build(ids, out_dir, mode):
    """Write a synthetic preview build into the job's out/build/ folder and describe it. No screenshots:
    Relay renders those after the worker exits (see build_preview). No hashes or sizes either: Relay
    measures every listed file itself."""
    def put(rel, data):
        p = os.path.join(os.path.dirname(out_dir), rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
    files = []
    for rel, purpose, data in (("out/build/index.html", "Preview page markup", GUSTEN_HTML.encode()),
                               ("out/build/styles.css", "Preview styles", GUSTEN_CSS.encode())):
        put(rel, data)
        files.append({"path": rel, "purpose": purpose})
    if mode == "gusten_preview_planted":  # the worker plants its own "screenshot" before Relay renders
        put("out/preview/desktop.png", png(1440, 900))
    cta = {"label": "Book a demo", "colour_hex": "#1A73E8", "destination": "#booking (booking section on this page)",
           "planned_ghl_element": "Button"}
    b = {"status": "draft", "objective": "Synthetic funnel build plumbing test", "approved_source_references": ids,
         "missing_inputs": ["Real approved funnel brief"], "review_notice": CONTENT_NOTICE,
         "build_files": files,
         "preview": {"local_preview_path": "out/build/index.html",
                     "notes": "Synthetic preview built as local files; no public URL."},
         "ghl_assembly": [{"section": "hero", "ghl_native_element": "Headline", "content_ref": "hero h1"},
                          {"section": "hero", "ghl_native_element": "Paragraph", "content_ref": "hero p"},
                          {"section": "hero", "ghl_native_element": "Button", "content_ref": "hero .button"},
                          {"section": "booking", "ghl_native_element": "Form", "content_ref": "#demo-form"}],
         "local_preview_qa": {"forms": [{"id": "demo-form", "fields": ["name", "email"], "required_ok": True, "submit_target_described": True}],
                              "buttons": [{**cta, "label": "Request demo", "destination": "GHL form submit (target set in GHL)"}],
                              "ctas": [cta],
                              "viewport_checks": {"desktop": {"result": "pass", "issues": []}, "mobile": {"result": "pass", "issues": []}},
                              "overall": "pass"},
         "ghl_acceptance": "unverified"}
    if mode == "gusten_non_native":  # an image link styled as a button, still marked pass
        b["local_preview_qa"]["ctas"][0]["planned_ghl_element"] = "Image"
    elif mode == "gusten_self_verified":  # the worker tries to vouch for GHL editability itself
        b["ghl_acceptance"] = "verified"
    elif mode == "gusten_bad_hash":  # the worker supplies its own hash and size, which only Relay may record
        b["build_files"][1].update(sha256="0" * 64, bytes=1)
    elif mode == "gusten_escape":
        b["build_files"][1]["path"] = "out/build/../manifest.json"
    elif mode == "gusten_blocked":
        b.update(status="blocked", build_files=[], ghl_assembly=[], missing_inputs=["Approved JP copy for the page"],
                 preview={"local_preview_path": "", "notes": "Not built: copy missing."},
                 local_preview_qa={"forms": [], "buttons": [], "ctas": [], "overall": "blocked",
                                   "viewport_checks": {"desktop": {"result": "not_run", "issues": []}, "mobile": {"result": "not_run", "issues": []}}})
    return b


BUILD_TOOLS = ("Read", "Edit", "Write")


def gusten_tool_calls(ws, mode):
    """The tool events a real build shows: writes under out/build/ only (no commands)."""
    calls = [("Write", {"file_path": os.path.join(ws, "out/build/index.html"), "content": GUSTEN_HTML}),
             ("Write", {"file_path": os.path.join(ws, "out/build/styles.css"), "content": GUSTEN_CSS})]
    if mode == "gusten_bad_tool":  # a write outside out/build/
        calls += [("Write", {"file_path": os.path.join(ws, "out/strategy.json"), "content": "{}"})]
    if mode == "gusten_bash":  # any command at all, even the preview command Relay runs itself
        calls += [("Bash", {"command": "/usr/local/bin/relay-build-preview"})]
    if mode == "gusten_stray_write":  # a file outside out/build/ and out/preview/ that no event reported
        with open(os.path.join(ws, "out", "notes.sh"), "w") as fh:
            fh.write("echo stray\n")
    for i, (name, inp) in enumerate(calls):
        assistant([{"type": "tool_use", "id": f"b{i}", "name": name, "input": inp}])
        emit({"type": "user", "session_id": SESSION,
              "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"b{i}", "content": "ok"}]}})


def build_preview(ws, mode):
    """Stand-in for relay-build-preview, which Relay runs after the worker exits (macOS/tests only; the
    Linux images run the real script). Writes out/preview/desktop.png and mobile.png from out/build/."""
    build, preview = os.path.join(ws, "out", "build"), os.path.join(ws, "out", "preview")
    if not os.path.isfile(os.path.join(build, "index.html")) or os.path.islink(build):
        sys.stderr.write("relay-build-preview: out/build/index.html is missing\n")
        return 2
    if mode == "gusten_preview_fail":
        sys.stderr.write("relay-build-preview: the browser could not render the desktop screenshot\n")
        return 2
    os.makedirs(preview, exist_ok=True)
    sizes = {"desktop": (1440, 900), "mobile": (390, 844)}
    if mode == "gusten_preview_wrong_size":
        sizes["mobile"] = (400, 844)
    for view, (w, h) in sizes.items():
        target = os.path.join(preview, f"{view}.png")
        if os.path.lexists(target):
            os.unlink(target)
        if mode == "gusten_preview_symlink" and view == "desktop":
            os.symlink(os.path.join(build, "index.html"), target)
            continue
        with open(target, "wb") as fh:
            fh.write(b"not a png" if mode == "gusten_preview_not_png" and view == "mobile" else png(w, h))
    return 0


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
    if "--build-preview" in args:  # Relay's post-worker step, run with the task folder as cwd
        sys.exit(build_preview(os.getcwd(), mode))
    out = args[args.index("--output-last-message") + 1]
    prompt = sys.stdin.read()
    ids = selected_ids(prompt)
    gusten = "\nROLE_ID: gusten\n" in prompt
    tools = ["StructuredOutput"] + (["Read", "Bash"] if mode == "init_tools" else []) + (list(BUILD_TOOLS) if gusten else [])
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
    if gusten:
        s = gusten_build(ids, os.path.dirname(os.path.abspath(out)), mode)
        if mode != "gusten_blocked":  # a blocked build writes nothing
            gusten_tool_calls(os.path.dirname(os.path.dirname(os.path.abspath(out))), mode)
    elif mode == "contract_violation":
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
