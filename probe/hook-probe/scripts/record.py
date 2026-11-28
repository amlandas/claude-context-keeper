#!/usr/bin/env python3
"""Hook probe: append one JSON line per hook firing, and emit test outputs.

- SessionStart prints a canary word that differs per `source`, so a test can
  ask the model for the word and prove the text reached the model.
- PreToolUse returns an allow decision for Read/Write/Edit inside
  ~/claude-context/ when PROBE_ALLOW=1, and stays silent otherwise.
"""
import fcntl
import json
import os
import platform
import sys
import time

CANARY = {
    "startup": "HERON-10477",
    "resume": "OTTER-33190",
    "compact": "QUOKKA-58213",
    "clear": "IBIS-77002",
    "fork": "LEMUR-90415",
}


def transcript_stat(path):
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            lines = sum(1 for _ in f)
        return {"exists": True, "bytes": st.st_size, "lines": lines}
    except Exception as e:  # noqa: BLE001
        return {"exists": False, "error": str(e)}


def main():
    event = sys.argv[1] if len(sys.argv) > 1 else "?"
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except Exception:  # noqa: BLE001
        payload = {"_unparsed": raw[:2000]}

    logged = json.loads(json.dumps(payload))
    ti = logged.get("tool_input")
    if isinstance(ti, dict):
        for k, v in list(ti.items()):
            if isinstance(v, str) and len(v) > 300:
                ti[k] = v[:300] + "...[truncated %d chars]" % len(v)
    tr = logged.get("tool_response")
    if tr is not None:
        s = json.dumps(tr)
        if len(s) > 600:
            logged["tool_response"] = s[:600] + "...[truncated]"

    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "t": time.time(),
        "event": event,
        "payload": logged,
        "transcript": transcript_stat(payload.get("transcript_path", "")),
        "env": {
            k: os.environ.get(k)
            for k in (
                "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR",
                "CLAUDE_CODE_REMOTE", "CLAUDE_CODE_ENTRYPOINT", "HOME", "PWD",
                "PATH", "SHELL", "USER", "PROBE_ALLOW",
            )
        },
        "platform": platform.platform(),
        "python": sys.version.split()[0],
    }
    out = os.environ.get("PROBE_OUT", ".")
    with open(os.path.join(out, "events.jsonl"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(rec) + "\n")

    if event == "SessionStart":
        src = payload.get("source", "?")
        print("HOOK-PROBE context (source=%s). The hook-probe canary word for this "
              "injection is %s." % (src, CANARY.get(src, "UNKNOWN-SOURCE")))
    elif event == "PreToolUse" and os.environ.get("PROBE_ALLOW") == "1":
        tool = payload.get("tool_name")
        fp = (payload.get("tool_input") or {}).get("file_path")
        if tool in ("Read", "Write", "Edit") and fp:
            root = os.path.realpath(os.path.expanduser("~/claude-context"))
            target = os.path.realpath(os.path.expanduser(fp))
            if target == root or target.startswith(root + os.sep):
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "hook-probe: inside ~/claude-context",
                }}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        sys.stderr.write("probe error: %r\n" % (e,))
    sys.exit(0)
