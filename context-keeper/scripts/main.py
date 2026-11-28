#!/usr/bin/env python3
"""Single entry point for every context-keeper hook.

Usage: main.py <command>   with the hook's JSON on stdin.

Contract with Claude Code, which every command must honour:
  - always exit 0, whatever happens
  - print nothing on failure (a broken hook must look like an absent hook)
  - finish well inside the hook timeout (a self-imposed deadline enforces it)
Failures go to ~/claude-context/.plugin/errors.log.
"""
import os
import sys

if sys.version_info < (3, 6):
    sys.exit(3)  # tells hook.sh to try another interpreter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Seconds each command may run before it gives up. Kept below the matching
# `timeout` in hooks/hooks.json so we stop ourselves cleanly first.
DEADLINES = {
    "approve": 3.0,
    "post-write": 6.0,
    "session-start": 10.0,
    "user-prompt": 6.0,
    "stop": 10.0,
    "pre-compact": 50.0,
    "post-compact": 10.0,
    "session-end": 1.2,  # Claude Code gives SessionEnd hooks 1.5s in total
}


class Deadline(BaseException):
    """Raised by the alarm. A BaseException so that no ordinary
    `except Exception` in a handler can swallow it and run on with no limit."""


def _on_alarm(signum, frame):  # noqa: ARG001
    raise Deadline("hook exceeded its deadline")


def dispatch(cmd, payload):
    if cmd == "approve":
        from ctxkeeper import approve
        return approve.handle(payload)
    if cmd == "post-write":
        from ctxkeeper import index
        return index.handle_post_write(payload)
    if cmd == "session-start":
        from ctxkeeper import recall
        return recall.handle_session_start(payload)
    if cmd == "user-prompt":
        from ctxkeeper import recall
        return recall.handle_user_prompt(payload)
    if cmd == "stop":
        from ctxkeeper import capture
        return capture.handle_stop(payload)
    if cmd == "pre-compact":
        from ctxkeeper import capture
        return capture.handle_pre_compact(payload)
    if cmd == "post-compact":
        from ctxkeeper import capture
        return capture.handle_post_compact(payload)
    if cmd == "session-end":
        from ctxkeeper import capture
        return capture.handle_session_end(payload)
    raise ValueError("unknown command: %r" % (cmd,))


def main(argv):
    import json
    import signal
    import time

    cmd = argv[1] if len(argv) > 1 else ""
    started = time.time()
    session_id = None
    result = "ok"
    out = None
    try:
        os.umask(0o077)
        if os.environ.get("CLAUDE_CODE_REMOTE") == "true":
            return 0  # cloud sessions are out of scope
        if os.environ.get("CLAUDE_CONTEXT_DISABLE") == "1":
            return 0
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, DEADLINES.get(cmd, 8.0))
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        session_id = payload.get("session_id")
        out = dispatch(cmd, payload)
        signal.setitimer(signal.ITIMER_REAL, 0)
        if cmd == "approve":
            result = "allow" if out else "silent"
    except BaseException as exc:  # noqa: BLE001 - nothing may escape a hook
        out = None
        result = "ERROR %s" % type(exc).__name__
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
            from ctxkeeper import store
            store.log_error(cmd, note=repr(exc)[:300])
        except BaseException:  # noqa: BLE001
            pass
    try:
        if out:
            sys.stdout.write(out)
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001
        pass
    try:
        # approve runs on every file tool call; only log when it acted.
        if not (cmd == "approve" and result == "silent"):
            from ctxkeeper import store
            store.log_hook(cmd, session_id, int((time.time() - started) * 1000), result)
    except BaseException:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv)
    finally:
        os._exit(0)
