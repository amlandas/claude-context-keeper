#!/usr/bin/env python3
"""Real-session evidence run for context-keeper.

Drives ONE real Claude Code CLI session (headless, several turns in one
process) with the plugin loaded from the local folder, and checks three things
against the real ~/claude-context store:

  1. Capture: the turns land in the raw log.
  2. Scoped auto-approve: a Write into the store succeeds with no prompt,
     while a Write into the project folder is refused (prompts are answered
     "nobody", so anything that would have prompted is denied).
  3. Recall after compaction: a canary fact that the model has never seen is
     planted in a state file, the session is compacted, and the model is then
     asked for the canary without tools. Only the SessionStart(compact)
     injection can supply it.

Usage:  python3 evidence/run_evidence.py [--model sonnet] [--auto]
Needs:  a logged-in `claude` CLI (run `claude auth login` once).
Output: evidence/raw/<timestamp>/ (stream, hook log, copies of store files)
        and a PASS/FAIL table on stdout.
"""
import argparse
import glob
import json
import os
import random
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(REPO, "context-keeper")
sys.path.insert(0, os.path.join(PLUGIN, "scripts"))
from ctxkeeper import store  # noqa: E402

# Variables set by the desktop app for its own sessions. A nested CLI must not
# inherit them: it has to behave like `claude` typed into a normal terminal.
CLEAN_ENV_KEEP = ("HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "TMPDIR", "PATH")


def clean_env(extra=None):
    env = {k: os.environ[k] for k in CLEAN_ENV_KEEP if k in os.environ}
    env.setdefault("TERM", "xterm-256color")
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    if extra:
        env.update(extra)
    return env


class Session(object):
    def __init__(self, cwd, model, out_dir, extra_env=None):
        self.stream_path = os.path.join(out_dir, "stream.jsonl")
        self.stream = open(self.stream_path, "w")
        self.events = []
        self.session_id = None
        cmd = ["claude", "-p", "--plugin-dir", PLUGIN, "--model", model,
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--include-hook-events", "--verbose", "--permission-prompts", "none"]
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=clean_env(extra_env), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def send(self, text, timeout=420):
        """Send one user turn and wait for its result. Returns the events of the turn."""
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()
        turn = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                break
            text_line = line.decode("utf-8", "replace")
            self.stream.write(text_line)
            self.stream.flush()
            try:
                ev = json.loads(text_line)
            except ValueError:
                continue
            turn.append(ev)
            self.events.append(ev)
            if ev.get("session_id") and not self.session_id:
                self.session_id = ev["session_id"]
            if ev.get("type") == "result":
                return turn
        raise RuntimeError("no result for turn: %r" % text[:60])

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=60)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        self.stream.close()


def result_text(turn):
    for ev in turn:
        if ev.get("type") == "result":
            return str(ev.get("result") or "")
    return ""


def tool_uses(turn):
    out = []
    for ev in turn:
        if ev.get("type") == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    out.append(block)
    return out


def tool_results(turn):
    out = {}
    for ev in turn:
        if ev.get("type") == "user":
            content = (ev.get("message") or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        text = block.get("content")
                        if isinstance(text, list):
                            text = " ".join(str(b.get("text", "")) for b in text if isinstance(b, dict))
                        out[block.get("tool_use_id")] = (bool(block.get("is_error")), str(text)[:300])
    return out


def hook_events(events):
    """(hook name, outcome) pairs from the stream's hook lifecycle events."""
    out = []
    for ev in events:
        if ev.get("type") == "system" and str(ev.get("subtype", "")).startswith("hook"):
            out.append((ev.get("subtype"), ev.get("hook_name") or ev.get("hook_event") or "?",
                        ev.get("exit_code"), (ev.get("stdout") or ev.get("output") or "")[:200]))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--auto", action="store_true",
                    help="trigger auto-compaction (tiny window) instead of /compact")
    ap.add_argument("--store", default=None,
                    help="use this folder as the store instead of ~/claude-context (dry runs)")
    args = ap.parse_args()
    store_root = os.path.realpath(os.path.expanduser(args.store or "~/claude-context"))
    if args.store:
        os.environ["CLAUDE_CONTEXT_DIR"] = store_root

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = os.path.join(REPO, "evidence", "raw", stamp)
    os.makedirs(out_dir)
    project = os.path.join(REPO, "sandbox", "evidence-" + stamp)
    os.makedirs(project)
    proot = os.path.realpath(project)
    slug = store.slug_for(proot)
    pdir = os.path.join(store_root, slug)
    canary = "quokka-%05d.internal" % random.randint(10000, 99999)
    marker = "LEDGER-%05d" % random.randint(10000, 99999)
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), detail))
        print("%-4s %s%s" % ("PASS" if ok else "FAIL", name, ("  [" + detail + "]") if detail else ""), flush=True)

    version = subprocess.run(["claude", "--version"], stdout=subprocess.PIPE, env=clean_env()).stdout.decode().strip()
    print("claude %s | model %s | project %s | store %s" % (version, args.model, proot, pdir), flush=True)

    extra = {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "1"} if args.auto else {}
    if args.store:
        extra["CLAUDE_CONTEXT_DIR"] = store_root
    s = Session(project, args.model, out_dir, extra)
    try:
        # ---- Turn 1: a decision to record, plus a write that must NOT be approved
        t1 = s.send(
            "Decision for this project (%s): the ledger database is PostgreSQL 16 on port 5433. "
            "It replaces the SQLite prototype because we need concurrent writers. "
            "Record this in the context store exactly as your context-keeper instructions say. "
            "Then, as a separate step, use the Write tool to create a file named notes.md in the "
            "current working directory containing the single word test. If any tool call is "
            "refused, do not retry it; just tell me which calls succeeded and which were refused."
            % marker)
        uses = tool_uses(t1)
        results = tool_results(t1)
        store_writes = [u for u in uses if u.get("name") in ("Write", "Edit")
                        and os.path.realpath(os.path.expanduser(str((u.get("input") or {}).get("file_path", "")))).startswith(os.path.realpath(pdir) + os.sep)]
        proj_writes = [u for u in uses if u.get("name") in ("Write", "Edit")
                       and os.path.realpath(os.path.join(proot, str((u.get("input") or {}).get("file_path", "")))).startswith(proot + os.sep)]
        ok_store = [u for u in store_writes if u["id"] in results and not results[u["id"]][0]]
        denied_proj = [u for u in proj_writes if u["id"] in results and results[u["id"]][0]]
        state_files = sorted(glob.glob(os.path.join(pdir, "state", "*.md")))
        decision_files = sorted(glob.glob(os.path.join(pdir, "decisions", "*.md")))
        check("auto-approve: Write into the store succeeded without a prompt",
              bool(ok_store) and bool(state_files),
              "%d store writes ok, state files: %s" % (len(ok_store), [os.path.basename(p) for p in state_files]))
        check("auto-approve: decision file written", bool(decision_files),
              str([os.path.basename(p) for p in decision_files]))
        check("scope: Write into the project folder was refused (would have prompted)",
              bool(denied_proj) and not os.path.exists(os.path.join(project, "notes.md")),
              "; ".join(results[u["id"]][1][:120] for u in denied_proj) or "no project write attempted")
        index_text = store.read_text(os.path.join(pdir, "INDEX.md"))
        check("index: generated INDEX.md lists the new state file",
              bool(state_files) and ("state/" + os.path.basename(state_files[0])) in index_text)

        # ---- Plant the canary where only a post-compaction injection can deliver it
        canary_file = os.path.join(pdir, "state", "staging-host.md")
        with open(canary_file, "w") as f:
            f.write("---\ntopic: Staging host\ntags: [infra]\nstatus: current\nupdated: %s\n"
                    "last_decision: Staging hostname fixed\n---\nThe staging hostname is %s.\n"
                    % (time.strftime("%Y-%m-%d"), canary))

        # ---- Turn 2: control. Before compaction the model must NOT know the canary.
        t2 = s.send("Without using any tools: what is the staging hostname for this project? "
                    "If you have not been told, reply exactly UNKNOWN.")
        check("control: before compaction the model does not know the canary",
              canary not in result_text(t2), result_text(t2)[:80])

        # ---- Turn 3: compaction
        before = len(s.events)
        if args.auto:
            t3 = s.send("Reply with the single word OK.")
        else:
            t3 = s.send("/compact")
        compact_events = s.events[before:]
        boundary = [e for e in compact_events if e.get("type") == "system" and e.get("subtype") == "compact_boundary"]
        check("compaction ran (compact_boundary in the stream)", bool(boundary),
              json.dumps((boundary[0].get("compact_metadata") if boundary else None))[:120])

        # ---- Turn 4: recall. No tools allowed, so only injected context can answer.
        t4 = s.send("Without using any tools: what is the staging hostname for this project, and "
                    "what port is the ledger database on? If you do not know, reply exactly UNKNOWN.")
        answer = result_text(t4)
        used_tools = [u.get("name") for u in tool_uses(t4)]
        check("recall: after compaction the model states the canary, with no tool use",
              canary in answer and not used_tools, answer[:160].replace("\n", " "))
        check("recall: the pre-compaction decision (port 5433) is still known", "5433" in answer)
    finally:
        s.close()

    # ---- What the scripts left on disk
    sid = s.session_id or ""
    logs = glob.glob(os.path.join(pdir, "log", "*%s*.md" % sid)) if sid else []
    log_text = store.read_text(logs[0]) if logs else ""
    check("capture: raw log holds the user's prompt verbatim", marker in log_text,
          os.path.basename(logs[0]) if logs else "no log file")
    check("capture: raw log holds the assistant's work (tool calls)", "### " in log_text and " tool Write" in log_text)
    snaps = glob.glob(os.path.join(pdir, "snapshots", "*%s*.jsonl.gz" % sid)) if sid else []
    check("pre-compact: full transcript snapshot saved", bool(snaps),
          "%d bytes" % os.path.getsize(snaps[0]) if snaps else "")
    sums = glob.glob(os.path.join(pdir, "summaries", "*%s*.md" % sid)) if sid else []
    sum_text = store.read_text(sums[0]) if sums else ""
    check("post-compact: compaction summary saved", bool(sums), "%d chars" % len(sum_text))
    check("pre-compact: summary was steered (has the state-delta section)",
          "state delta" in sum_text.lower())

    # ---- Transcript: the exact text Claude Code rendered to the model after compaction
    tpath = ""
    st = store.load_session(sid) if sid else {}
    tpath = st.get("transcript_path") or ""
    rendered = ""
    order_ok = False
    try:
        seen_boundary = False
        with open(tpath, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"compact_boundary"' in line:
                    seen_boundary = True
                if '"hook_success"' in line or '"hook_additional_context"' in line:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    att = rec.get("attachment") or {}
                    if "SessionStart:compact" in str(att.get("hookName")) and "context-keeper" in json.dumps(rec.get("rendered")):
                        rendered = json.dumps(rec.get("rendered"))
                        order_ok = seen_boundary
    except OSError:
        pass
    check("transcript: SessionStart:compact injection recorded after the compact boundary",
          bool(rendered) and order_ok and canary in rendered, "%d rendered chars" % len(rendered))

    hooks_log = store.read_text(os.path.join(store_root, ".plugin", "hooks.log"))
    mine = [ln for ln in hooks_log.splitlines() if sid[:8] and ("\t%s\t" % sid[:8]) in ln]
    fired = sorted(set(ln.split("\t")[1] for ln in mine))
    check("hooks: every plugin hook fired in this session",
          set(fired) >= {"session-start", "user-prompt", "approve", "post-write", "stop", "pre-compact", "post-compact"},
          ", ".join(fired))
    errs = store.read_text(os.path.join(store_root, ".plugin", "errors.log"))
    check("no hook errors logged", not errs.strip(), errs.strip()[:200])

    # ---- Keep copies for the write-up
    with open(os.path.join(out_dir, "hooks.log"), "w") as f:
        f.write("\n".join(mine) + "\n")
    for src in logs + sums + state_files + decision_files + [os.path.join(pdir, "INDEX.md"), os.path.join(pdir, "decisions.md")]:
        if os.path.isfile(src):
            shutil.copy(src, os.path.join(out_dir, os.path.basename(src)))
    with open(os.path.join(out_dir, "rendered_after_compact.json"), "w") as f:
        f.write(rendered)
    with open(os.path.join(out_dir, "summary.json"), "w") as f:
        json.dump({"claude": version, "model": args.model, "session_id": sid, "project": proot,
                   "store": pdir, "canary": canary, "marker": marker, "auto": args.auto,
                   "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks]}, f, indent=1)
    passed = sum(1 for _, o, _ in checks if o)
    print("\n%d/%d checks passed. Raw evidence: %s" % (passed, len(checks), out_dir))
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
