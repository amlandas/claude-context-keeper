"""End-to-end tests: drive the real hook.sh exactly as Claude Code does
(hook JSON on stdin, one process per hook firing) through a whole session,
then inject failures and run sessions in parallel.

These need no model and no login. What they cannot show is that Claude Code
itself delivers the output to the model; that is covered by the real-session
evidence in docs/evidence.md.
"""
import gzip
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "context-keeper", "scripts")
HOOK = os.path.join(SCRIPTS, "hook.sh")
sys.path.insert(0, SCRIPTS)

from ctxkeeper import store  # noqa: E402


def rec_user(uuid, text, ts):
    return {"type": "user", "uuid": uuid, "timestamp": ts, "isSidechain": False,
            "message": {"role": "user", "content": text}}


def rec_assistant(uuid, text, ts):
    return {"type": "assistant", "uuid": uuid, "timestamp": ts, "isSidechain": False,
            "message": {"role": "assistant", "model": "claude-test", "content": [{"type": "text", "text": text}]}}


def rec_tool(uuid, name, tool_input, ts):
    return {"type": "assistant", "uuid": uuid, "timestamp": ts, "isSidechain": False,
            "message": {"role": "assistant", "model": "claude-test",
                        "content": [{"type": "tool_use", "id": "toolu_" + uuid, "name": name, "input": tool_input}]}}


class E2EBase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ck-e2e-"))
        self.root = os.path.join(self.tmp, "claude-context")
        self.project = os.path.join(self.tmp, "my project")
        os.makedirs(self.project)
        self._env = dict(os.environ)
        os.environ["CLAUDE_CONTEXT_DIR"] = self.root
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        os.environ.pop("CLAUDE_CODE_REMOTE", None)
        self.slug = store.slug_for(os.path.realpath(self.project))
        self.pdir = os.path.join(self.root, self.slug)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        for dirpath, dirnames, _ in os.walk(self.tmp):
            for d in dirnames:
                try:
                    os.chmod(os.path.join(dirpath, d), 0o700)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def transcript(self, sid):
        return os.path.join(self.tmp, "transcripts", sid + ".jsonl")

    def append(self, sid, *records):
        path = self.transcript(sid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")

    def hook(self, cmd, sid="sess-0001-aaaa", extra_env=None, **fields):
        payload = {"session_id": sid, "cwd": self.project, "transcript_path": self.transcript(sid),
                   "permission_mode": "default"}
        payload.update(fields)
        env = dict(os.environ)
        if extra_env:
            env.update(extra_env)
        t0 = time.time()
        r = subprocess.run([HOOK, cmd], input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=env, timeout=60)
        r.elapsed = time.time() - t0
        r.text = r.stdout.decode("utf-8", "replace")
        return r

    def read(self, *parts):
        return store.read_text(os.path.join(self.pdir, *parts))

    def errors(self):
        return store.read_text(os.path.join(self.root, ".plugin", "errors.log"))


class FullSessionLifecycle(E2EBase):
    def test_lifecycle(self):
        sid = "sess-0001-aaaa"

        # 1. Startup on an empty store: small injection, no errors.
        r = self.hook("session-start", source="startup", hook_event_name="SessionStart")
        self.assertEqual(r.returncode, 0)
        self.assertIn("<context-keeper>", r.text)
        self.assertIn("</context-keeper>", r.text)
        self.assertIn("empty", r.text)
        self.assertLess(len(r.text), 1500)
        for sub in ("state", "decisions", "log", "snapshots", "summaries"):
            self.assertTrue(os.path.isdir(os.path.join(self.pdir, sub)), sub)

        # 2. A turn happens; Stop captures it into the raw log.
        self.append(sid,
                    rec_user("u1", "Let us use PostgreSQL 16 for the ledger. MARKER-ALPHA-7731", "2026-11-25T10:00:00.000Z"),
                    rec_tool("t1", "Bash", {"command": "psql --version", "description": "check"}, "2026-11-25T10:00:02.000Z"),
                    rec_assistant("a1", "Agreed: PostgreSQL 16, port 5433.", "2026-11-25T10:00:05.000Z"))
        r = self.hook("stop", hook_event_name="Stop", stop_hook_active=False)
        self.assertEqual((r.returncode, r.text), (0, ""))
        logs = os.listdir(os.path.join(self.pdir, "log"))
        self.assertEqual(len(logs), 1)
        log_text = self.read("log", logs[0])
        self.assertIn("MARKER-ALPHA-7731", log_text)
        self.assertIn("psql --version", log_text)
        self.assertIn("port 5433", log_text)

        # 3. Stop again with nothing new: nothing duplicated.
        self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.read("log", logs[0]).count("MARKER-ALPHA-7731"), 1)

        # 4. The model records the decision. The write is pre-approved...
        state_file = os.path.join(self.pdir, "state", "database.md")
        r = self.hook("approve", hook_event_name="PreToolUse", tool_name="Write",
                      tool_input={"file_path": state_file, "content": "x"})
        self.assertEqual(json.loads(r.text)["hookSpecificOutput"]["permissionDecision"], "allow")
        # ...while a write next to the project is not.
        r = self.hook("approve", hook_event_name="PreToolUse", tool_name="Write",
                      tool_input={"file_path": os.path.join(self.project, "notes.md"), "content": "x"})
        self.assertEqual(r.text, "")

        with open(state_file, "w") as f:
            f.write("---\ntopic: Database\ntags: [db, ledger]\nstatus: current\nupdated: 2026-11-25\n"
                    "last_decision: PostgreSQL 16 on port 5433\n---\nLedger runs on PostgreSQL 16, port 5433. STATE-BODY-MARK\n")
        dec_file = os.path.join(self.pdir, "decisions", "2026-11-25-postgres.md")
        with open(dec_file, "w") as f:
            f.write("---\ndate: 2026-11-25\ntopic: Database\ndecision: Use PostgreSQL 16\nreplaces: SQLite prototype\n"
                    "why: Needs concurrent writers\nstate: state/database.md\n---\n")
        for path in (state_file, dec_file):
            r = self.hook("post-write", hook_event_name="PostToolUse", tool_name="Write",
                          tool_input={"file_path": path, "content": "x"}, tool_response={"filePath": path})
            self.assertEqual((r.returncode, r.text), (0, ""))
        index = self.read("INDEX.md")
        self.assertIn("state/database.md", index)
        self.assertIn("PostgreSQL 16 on port 5433", index)
        self.assertIn("db, ledger", index)
        self.assertIn("SQLite prototype", self.read("decisions.md"))

        # 5. Compaction: snapshot before, summary after.
        r = self.hook("pre-compact", hook_event_name="PreCompact", trigger="manual", custom_instructions=None)
        self.assertEqual(r.returncode, 0)
        self.assertIn("State delta for context-keeper", r.text)
        snaps = [n for n in os.listdir(os.path.join(self.pdir, "snapshots")) if n.endswith(".jsonl.gz")]
        self.assertEqual(len(snaps), 1)
        with gzip.open(os.path.join(self.pdir, "snapshots", snaps[0]), "rb") as f:
            snap = f.read()
        with open(self.transcript(sid), "rb") as f:
            self.assertEqual(snap, f.read())

        r = self.hook("post-compact", hook_event_name="PostCompact", trigger="manual",
                      compact_summary="Summary text. SUMMARY-MARK-5521\n## State delta for context-keeper\nNo decisions.")
        self.assertEqual((r.returncode, r.text), (0, ""))
        sums = os.listdir(os.path.join(self.pdir, "summaries"))
        self.assertEqual(len(sums), 1)
        self.assertIn("SUMMARY-MARK-5521", self.read("summaries", sums[0]))

        # 6. Recall right after compaction: state body is back, within the cap.
        r = self.hook("session-start", source="compact", hook_event_name="SessionStart")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Compaction just ran", r.text)
        self.assertIn("STATE-BODY-MARK", r.text)
        self.assertIn("state/database.md", r.text)
        self.assertIn(logs[0], r.text)
        self.assertIn("summaries/%s_N.md" % logs[0][:-3], r.text)
        self.assertLessEqual(len(r.text), 9000)
        self.assertTrue(r.text.rstrip().endswith("</context-keeper>"))

        # 7. A new session in the same project sees the same state.
        r = self.hook("session-start", sid="sess-0002-bbbb", source="startup", hook_event_name="SessionStart")
        self.assertIn("STATE-BODY-MARK", r.text)
        self.assertNotIn("Compaction just ran", r.text)

        # 8. Session end is quick and silent.
        r = self.hook("session-end", hook_event_name="SessionEnd", reason="other")
        self.assertEqual((r.returncode, r.text), (0, ""))
        self.assertLess(r.elapsed, 1.5)

        self.assertEqual(self.errors(), "")

    def test_files_are_private(self):
        self.hook("session-start", source="startup")
        self.append("sess-0001-aaaa", rec_user("u1", "hello", "2026-11-25T10:00:00.000Z"))
        self.hook("stop")
        for dirpath, dirnames, filenames in os.walk(self.root):
            for name in dirnames + filenames:
                mode = stat.S_IMODE(os.stat(os.path.join(dirpath, name)).st_mode)
                self.assertEqual(mode & 0o077, 0, "%s is %o" % (os.path.join(dirpath, name), mode))

    def test_nudge_fires_after_many_turns_then_backs_off(self):
        sid = "sess-0001-aaaa"
        self.hook("session-start", source="startup")
        outputs = []
        for i in range(1, 25):
            self.append(sid, rec_user("u%d" % i, "prompt %d" % i, "2026-11-25T10:%02d:00.000Z" % i),
                        rec_assistant("a%d" % i, "answer %d" % i, "2026-11-25T10:%02d:30.000Z" % i))
            r = self.hook("user-prompt", hook_event_name="UserPromptSubmit", prompt="prompt %d" % (i + 1))
            self.assertEqual(r.returncode, 0)
            outputs.append(r.text)
        nudges = [i + 1 for i, o in enumerate(outputs) if o]
        self.assertEqual(nudges, [8, 24], "nudge at 8 turns, then backoff to 16 more")
        self.assertIn("<context-keeper>", outputs[7])
        self.assertLess(len(outputs[7]), 700)


class FailuresNeverBreakTheSession(E2EBase):
    ALL = ("session-start", "user-prompt", "approve", "post-write", "stop", "pre-compact", "post-compact", "session-end")

    def test_garbage_stdin(self):
        for cmd in self.ALL:
            for text in (b"", b"not json", b"[]", b'{"session_id": 5, "transcript_path": 7, "cwd": []}', b"\xff\xfe\x00"):
                r = subprocess.run([HOOK, cmd], input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                self.assertEqual(r.returncode, 0, (cmd, text))
                if cmd != "pre-compact":
                    self.assertNotIn(b"Traceback", r.stdout)

    def test_missing_transcript(self):
        for cmd in self.ALL:
            r = self.hook(cmd, transcript_path=os.path.join(self.tmp, "nope.jsonl"), source="startup",
                          tool_name="Write", tool_input={"file_path": "/x"}, compact_summary="s")
            self.assertEqual(r.returncode, 0, cmd)

    def test_unwritable_store(self):
        os.makedirs(self.root)
        os.chmod(self.root, 0o500)
        try:
            for cmd in self.ALL:
                r = self.hook(cmd, source="startup", tool_name="Write", tool_input={"file_path": "/x"})
                self.assertEqual(r.returncode, 0, cmd)
                self.assertNotIn("Traceback", r.text)
        finally:
            os.chmod(self.root, 0o700)

    def test_store_path_is_a_file(self):
        with open(self.root, "w") as f:
            f.write("not a directory")
        for cmd in self.ALL:
            r = self.hook(cmd, source="startup", tool_name="Write", tool_input={"file_path": "/x"})
            self.assertEqual(r.returncode, 0, cmd)
            self.assertNotIn("Traceback", r.text)

    def test_corrupt_session_state_recovers(self):
        sid = "sess-0001-aaaa"
        self.hook("session-start", source="startup")
        with open(store.session_path(sid), "w") as f:
            f.write("{ this is not json")
        self.append(sid, rec_user("u1", "after corruption RECOVER-MARK", "2026-11-25T10:00:00.000Z"))
        r = self.hook("stop")
        self.assertEqual(r.returncode, 0)
        logs = os.listdir(os.path.join(self.pdir, "log"))
        self.assertTrue(any("RECOVER-MARK" in self.read("log", n) for n in logs))

    def test_malformed_state_files_do_not_break_recall(self):
        self.hook("session-start", source="startup")
        sdir = os.path.join(self.pdir, "state")
        with open(os.path.join(sdir, "no-front-matter.md"), "w") as f:
            f.write("just a body NOFM-MARK\n")
        with open(os.path.join(sdir, "broken.md"), "w") as f:
            f.write("---\ntopic: [unclosed\nstatus: WEIRD\n: : :\n")
        with open(os.path.join(sdir, "binary.md"), "wb") as f:
            f.write(b"\xff\xfe\x00\x01" * 100)
        r = self.hook("session-start", sid="sess-0002-bbbb", source="resume")
        self.assertEqual(r.returncode, 0)
        self.assertIn("NOFM-MARK", r.text)
        self.assertTrue(r.text.rstrip().endswith("</context-keeper>"))

    def test_remote_and_disabled_are_no_ops(self):
        for env in ({"CLAUDE_CODE_REMOTE": "true"}, {"CLAUDE_CONTEXT_DISABLE": "1"}):
            r = self.hook("session-start", extra_env=env, source="startup")
            self.assertEqual((r.returncode, r.text), (0, ""))
        self.assertFalse(os.path.exists(self.root))

    def test_stop_never_blocks(self):
        """No hook may ever ask Claude to continue: that is the loop guarantee."""
        sid = "sess-0001-aaaa"
        self.hook("session-start", source="startup")
        self.append(sid, rec_user("u1", "x", "2026-11-25T10:00:00.000Z"))
        for active in (False, True):
            r = self.hook("stop", hook_event_name="Stop", stop_hook_active=active)
            self.assertEqual(r.text, "")
        for name in ("capture.py", "recall.py", "index.py", "approve.py", "store.py"):
            src = store.read_text(os.path.join(SCRIPTS, "ctxkeeper", name))
            self.assertNotIn('"block"', src, name)
            self.assertNotIn("'block'", src, name)

    def test_hooks_are_fast(self):
        sid = "sess-0001-aaaa"
        self.hook("session-start", source="startup")
        big = [rec_user("u%d" % i, "prompt %d " % i + "x" * 500, "2026-11-25T10:00:00.000Z") for i in range(2000)]
        self.append(sid, *big)
        # a few large bookkeeping lines, like real transcripts have
        with open(self.transcript(sid), "a") as f:
            for _ in range(20):
                f.write(json.dumps({"type": "api-request-blob", "blob": "z" * 300000}) + "\n")
        first = self.hook("stop")
        self.assertLess(first.elapsed, 5.0, "first capture of a 7 MB transcript")
        timings = {}
        for cmd in ("stop", "user-prompt", "session-end", "approve", "post-write"):
            r = self.hook(cmd, tool_name="Read", tool_input={"file_path": "/etc/hosts"}, prompt="x")
            timings[cmd] = r.elapsed
            self.assertLess(r.elapsed, 1.0, "%s took %.2fs" % (cmd, r.elapsed))
        r = self.hook("session-start", source="resume")
        self.assertLess(r.elapsed, 2.0)


class ParallelSessions(E2EBase):
    def test_parallel_sessions_do_not_corrupt_the_store(self):
        sids = ["sess-%04d-para" % i for i in range(6)]
        turns = 12

        def run_session(sid):
            self.hook("session-start", sid=sid, source="startup")
            for t in range(turns):
                self.append(sid, rec_user("%s-u%d" % (sid, t), "MARK-%s-%d" % (sid, t), "2026-11-25T10:%02d:00.000Z" % t),
                            rec_assistant("%s-a%d" % (sid, t), "reply %d" % t, "2026-11-25T10:%02d:30.000Z" % t))
                self.hook("user-prompt", sid=sid, prompt="p")
                self.hook("stop", sid=sid)
                if t % 4 == 0:
                    path = os.path.join(self.pdir, "state", "%s-%d.md" % (sid, t))
                    with open(path, "w") as f:
                        f.write("---\ntopic: T %s %d\nstatus: current\nupdated: 2026-11-25\n---\nbody\n" % (sid, t))
                    self.hook("post-write", sid=sid, tool_name="Write", tool_input={"file_path": path})
            self.hook("pre-compact", sid=sid, trigger="auto")
            self.hook("post-compact", sid=sid, trigger="auto", compact_summary="summary for " + sid)
            self.hook("session-start", sid=sid, source="compact")
            self.hook("session-end", sid=sid, reason="other")

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(run_session, sids))

        # one log per session, each with exactly its own turns, once each
        logs = sorted(os.listdir(os.path.join(self.pdir, "log")))
        self.assertEqual(len(logs), len(sids))
        all_text = {n: self.read("log", n) for n in logs}
        for sid in sids:
            owner = [n for n, text in all_text.items() if "MARK-%s-0" % sid in text]
            self.assertEqual(len(owner), 1, sid)
            for t in range(turns):
                self.assertEqual(all_text[owner[0]].count("MARK-%s-%d\n" % (sid, t)), 1, (sid, t))
            for other in sids:
                if other != sid:
                    self.assertNotIn("MARK-%s-" % other, all_text[owner[0]])

        # the shared index is complete and well-formed
        self.hook("post-write", sid=sids[0], tool_name="Write",
                  tool_input={"file_path": os.path.join(self.pdir, "state", "%s-0.md" % sids[0])})
        index = self.read("INDEX.md")
        self.assertTrue(index.startswith("# Context index"))
        for sid in sids:
            for t in (0, 4, 8):
                self.assertIn("state/%s-%d.md" % (sid, t), index)
        self.assertEqual(len(os.listdir(os.path.join(self.pdir, "summaries"))), len(sids))
        self.assertEqual(len(os.listdir(os.path.join(self.pdir, "snapshots"))), len(sids))
        leftovers = [n for _, _, names in os.walk(self.root) for n in names if ".tmp." in n]
        self.assertEqual(leftovers, [])
        self.assertEqual(self.errors(), "")


if __name__ == "__main__":
    unittest.main()
