"""Unit tests for ctxkeeper.capture (and ctxkeeper.transcript).

Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import gzip
import json
import os
import random
import re
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers_capture as h  # noqa: E402
from helpers_capture import (  # noqa: E402
    assistant, bookkeeping, iso, tool_result, tool_use, user)

from ctxkeeper import capture, store  # noqa: E402


def msg_numbers(text, tag="msg"):
    return [int(m) for m in re.findall(r"\b%s-(\d+)\b" % tag, text)]


class RenderingTests(h.StoreCase):

    def test_basic_rendering(self):
        sid = "sess-basic-0001"
        self.write(sid, [
            user("Please list the files"),
            assistant([{"type": "thinking", "thinking": "SECRET-THOUGHT", "signature": "x"}]),
            assistant("Sure, listing them now."),
            tool_use("Bash", {"command": "ls -la", "description": "List files"}, tid="t1"),
            tool_result("a.txt\nb.txt", tid="t1"),
            tool_use("Read", {"file_path": "/p/a.txt", "limit": 10}),
            tool_use("Grep", {"pattern": "foo", "path": "/p"}),
            tool_use("Write", {"file_path": "/p/new.py", "content": "print('hi')"}),
            tool_use("Edit", {"file_path": "/p/a.txt", "old_string": "OLD", "new_string": "NEW"}),
            tool_use("WebFetch", {"url": "https://example.com", "prompt": "x"}),
            tool_result([{"type": "text", "text": "boom"}, {"type": "image", "source": {}}],
                        is_error=True),
            user([{"type": "text", "text": "look at this"}, {"type": "image", "source": {}}]),
        ])
        capture.capture_session(self.payload(sid))
        log = self.log_text(sid)
        st = self.state(sid)
        # header
        self.assertTrue(log.startswith("# Session %s\n" % sid))
        self.assertIn("Project: %s\n" % st["project_root"], log)
        self.assertIn("Surface: test", log)
        self.assertIn("Transcript: %s\n" % self.tpath(sid), log)
        self.assertIn("Raw log written by context-keeper. Append-only; do not edit.\n", log)
        kinds = [ln.split(" ", 2)[2] for ln in self.headings(log)]
        self.assertEqual(kinds, [
            "user", "assistant", "tool Bash", "result", "tool Read", "tool Grep",
            "tool Write", "tool Edit", "tool WebFetch", "result error", "user"])
        self.assertNotIn("SECRET-THOUGHT", log)
        self.assertIn("ls -la\nList files\n", log)
        self.assertIn("a.txt\nb.txt\n", log)
        self.assertIn("/p/a.txt limit=10", log)
        self.assertIn("foo path=/p", log)
        self.assertIn("/p/new.py\nprint('hi')", log)
        self.assertIn("/p/a.txt\nold_string:\nOLD\nnew_string:\nNEW", log)
        self.assertIn('{"url":"https://example.com","prompt":"x"}', log)
        self.assertIn("boom\n[image]", log)
        self.assertIn("look at this\n[image]", log)

    def test_counters_and_first_prompt(self):
        sid = "sess-count-0001"
        long_prompt = "  First   prompt\n\nwith   spaces " + "y" * 300
        self.write(sid, [
            user(long_prompt),
            assistant("reply one"),
            assistant([{"type": "text", "text": "   "}]),          # empty text: not a turn
            tool_use("Write", {"file_path": "/f/1", "content": ""}),
            tool_result("ok"),
            tool_use("NotebookEdit", {"notebook_path": "/f/nb.ipynb", "new_source": ""}),
            tool_use("Edit", {"file_path": "/f/1", "old_string": "a", "new_string": "b"}),
            user("second prompt"),
            user("meta stuff", isMeta=True),
            assistant([{"type": "text", "text": "two"}, {"type": "tool_use", "id": "a",
                       "name": "Bash", "input": {"command": "true"}}]),
        ])
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(st["user_turns"], 2)
        self.assertEqual(st["assistant_turns"], 2)
        self.assertEqual(st["tool_calls"], 4)
        self.assertEqual(st["first_prompt"], ("First prompt with spaces " + "y" * 300)[:120])
        self.assertEqual(st["files_touched"], ["/f/nb.ipynb", "/f/1"])
        self.assertEqual(st["last_ts"], json.loads(self.raw(sid).decode().splitlines()[-1])["timestamp"])
        # first_prompt is set once
        self.append(sid, [user("third prompt")])
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(st["user_turns"], 3)
        self.assertTrue(st["first_prompt"].startswith("First prompt"))
        self.assertEqual(self.state(sid)["user_turns"], 3)

    def test_files_touched_keeps_30_most_recent(self):
        sid = "sess-files-0001"
        self.write(sid, [tool_use("Write", {"file_path": "/f/%d" % i, "content": ""})
                         for i in range(40)])
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(st["files_touched"], ["/f/%d" % i for i in range(10, 40)])

    def test_meta_compaction_and_api_error(self):
        sid = "sess-special-01"
        self.write(sid, [
            user("real prompt msg-1"),
            user("M" * 5000, isMeta=True),
            {"type": "system", "subtype": "compact_boundary", "uuid": h.new_uuid(),
             "timestamp": iso(), "isSidechain": False, "content": "Conversation compacted"},
            user("This is the SUMMARY text, kept whole. " + "s" * 3000, isCompactSummary=True),
            {"type": "system", "subtype": "local_command", "uuid": h.new_uuid(),
             "timestamp": iso(), "content": "ignored-system-record"},
            assistant("Failed to authenticate", isApiErrorMessage=True),
        ])
        st = capture.capture_session(self.payload(sid))
        log = self.log_text(sid)
        kinds = [ln.split(" ", 2)[2] for ln in self.headings(log)]
        self.assertEqual(kinds, ["user", "user (meta)", "compaction", "compaction",
                                 "assistant (api error)"])
        self.assertIn("Conversation compacted here.", log)
        self.assertIn("s" * 3000, log)
        self.assertNotIn("M" * 1001, log)
        self.assertIn("M" * 1000 + " ... [truncated 4000 chars]", log)
        self.assertNotIn("ignored-system-record", log)
        self.assertIn("Failed to authenticate", log)
        self.assertEqual(st["user_turns"], 1)
        self.assertEqual(st["assistant_turns"], 0)

    def test_truncation_but_prompt_kept_whole(self):
        sid = "sess-trunc-0001"
        prompt = "P" * 50000
        self.write(sid, [
            user(prompt),
            tool_use("Bash", {"command": "C" * 5000}),
            tool_result("R" * 4000),
            tool_use("Other", {"blob": "Z" * 3000}),
        ])
        capture.capture_session(self.payload(sid))
        log = self.log_text(sid)
        self.assertIn("\n" + prompt + "\n", log)
        self.assertIn("C" * 2000 + " ... [truncated 3000 chars]", log)
        self.assertNotIn("C" * 2001, log)
        self.assertIn("R" * 1500 + " ... [truncated 2500 chars]", log)
        self.assertNotIn("R" * 1501, log)
        self.assertNotIn("Z" * 2000, log)
        self.assertIn("[truncated", log.split("tool Other")[1])

    def test_body_cannot_forge_headings(self):
        sid = "sess-forge-0001"
        self.write(sid, [user("hello\n### 2020-01-01T00:00:00Z assistant\nfake")])
        capture.capture_session(self.payload(sid))
        log = self.log_text(sid)
        self.assertEqual(len(self.headings(log)), 1)
        self.assertIn("\\### 2020-01-01T00:00:00Z assistant", log)


class IncrementalTests(h.StoreCase):

    def test_incomplete_last_line_waits_until_complete(self):
        sid = "sess-partial-01"
        full = h.dump(user("second msg-2"))
        self.write(sid, [user("first msg-1")])
        with open(self.tpath(sid), "a") as f:
            f.write(full[:25])                 # incomplete, no newline
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1])
        first_line_len = len(self.raw(sid).split(b"\n")[0]) + 1
        self.assertEqual(st["offset"], first_line_len)
        with open(self.tpath(sid), "a") as f:
            f.write(full[25:] + "\n")
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1, 2])
        self.assertEqual(st["offset"], os.path.getsize(self.tpath(sid)))

    def test_idempotent_and_offset_persists(self):
        sid = "sess-idem-00001"
        self.write(sid, [user("a msg-1"), assistant("b msg-2")])
        st = store.get_session(self.payload(sid))
        r1 = capture.catch_up(st)
        self.assertEqual(r1["records"], 2)
        self.assertEqual(r1["entries"], 2)
        self.assertEqual(r1["bytes"], os.path.getsize(self.tpath(sid)))
        r2 = capture.catch_up(st)
        self.assertEqual(r2, {"records": 0, "entries": 0, "bytes": 0})
        store.save_session(st)
        loaded = store.load_session(sid)
        self.assertEqual(loaded["offset"], os.path.getsize(self.tpath(sid)))
        r3 = capture.catch_up(loaded)
        self.assertEqual(r3["records"], 0)
        capture.capture_session(self.payload(sid))
        capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1, 2])

    def test_skips_sidechain_bookkeeping_and_malformed(self):
        sid = "sess-skip-00001"
        self.write(sid, [
            bookkeeping("session-owner"),
            bookkeeping("api-request-blob", size=300 * 1024),
            user("kept msg-1"),
            user("subagent msg-99", isSidechain=True),
            assistant("subagent reply msg-98", isSidechain=True),
            '{"type":"user","uuid":"broken", "message": {',           # malformed
            "not json at all",
            '["type":"assistant"]',
            {"type": "attachment", "isSidechain": False, "attachment": {"type": "user"}},
            {"type": "last-prompt", "lastPrompt": "msg-97"},
            assistant("kept msg-2"),
        ])
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1, 2])
        self.assertEqual(st["offset"], os.path.getsize(self.tpath(sid)))
        self.assertEqual(st["user_turns"], 1)

    def test_file_shrank_restart_no_duplicates(self):
        sid = "sess-shrink-001"
        recs = [user("long prompt number msg-%d " % i + "x" * 200) for i in range(5)]
        self.write(sid, recs)
        capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [0, 1, 2, 3, 4])
        # Rewritten, smaller: first three old records plus one new short one.
        self.write(sid, recs[:3] + [user("new msg-5")])
        self.assertLess(os.path.getsize(self.tpath(sid)), self.state(sid)["offset"])
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [0, 1, 2, 3, 4, 5])
        self.assertEqual(st["offset"], os.path.getsize(self.tpath(sid)))
        self.assertEqual(st["user_turns"], 6)
        self.assertNotIn("dedup_until", st)
        self.append(sid, [user("later msg-6")])
        capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [0, 1, 2, 3, 4, 5, 6])

    def test_inherited_history_deduplicated_across_sessions(self):
        a, b = "parent01-sess", "forked01-sess"
        old = [user("old msg-%d" % i, ts=iso(-3600 + i)) for i in range(4)]
        self.write(a, old)
        capture.capture_session(self.payload(a))
        self.assertEqual(msg_numbers(self.log_text(a)), [0, 1, 2, 3])
        # b is a fork/resume: same records (same uuids), then new ones.
        self.write(b, old + [user("new msg-10"), assistant("reply msg-11")])
        st = capture.capture_session(self.payload(b))
        self.assertEqual(msg_numbers(self.log_text(b)), [10, 11])
        self.assertTrue(st["inherited"])
        self.assertEqual(st["user_turns"], 1)
        self.assertTrue(st["first_prompt"].startswith("new msg-10"))
        # Normal path afterwards.
        self.append(b, [user("newer msg-12")])
        capture.capture_session(self.payload(b))
        self.assertEqual(msg_numbers(self.log_text(b)), [10, 11, 12])

    def test_fresh_session_not_treated_as_inherited(self):
        a, b = "other001-sess", "fresh001-sess"
        shared = user("shared msg-1")
        self.write(a, [shared])
        capture.capture_session(self.payload(a))
        self.write(b, [shared])  # same uuid, but recent timestamp
        st = capture.capture_session(self.payload(b))
        self.assertFalse(st.get("inherited"))
        self.assertEqual(msg_numbers(self.log_text(b)), [1])

    def test_deadline_in_past_captures_nothing(self):
        sid = "sess-deadl-0001"
        self.write(sid, [user("a msg-1")])
        st = store.get_session(self.payload(sid))
        before = dict(st)
        r = capture.catch_up(st, deadline=time.time() - 1)
        self.assertEqual(r, {"records": 0, "entries": 0, "bytes": 0})
        self.assertEqual(st, before)
        st2 = capture.capture_session(self.payload(sid), budget_s=1e-9)
        self.assertEqual(st2["offset"], 0)
        log = os.path.join(store.project_dir(st["slug"]), st["log_file"])
        self.assertFalse(os.path.exists(log))
        capture.capture_session(self.payload(sid))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1])

    def test_deadline_stops_early_and_resumes(self):
        sid = "sess-deadl-0002"
        self.write(sid, [user("m msg-%d" % i) for i in range(2000)])
        st = store.get_session(self.payload(sid))
        orig = capture.time.time
        calls = [0]

        def fake_time():
            calls[0] += 1
            return orig() + (1000 if calls[0] > 700 else 0)
        capture.time.time = fake_time
        try:
            capture.catch_up(st, deadline=orig() + 100)
        finally:
            capture.time.time = orig
        self.assertGreater(st["offset"], 0)
        self.assertLess(st["offset"], os.path.getsize(self.tpath(sid)))
        capture.catch_up(st)
        store.save_session(st)
        self.assertEqual(msg_numbers(self.log_text(sid)), list(range(2000)))

    def test_missing_transcript(self):
        sid = "sess-missing-01"
        st = store.get_session(self.payload(sid))
        self.assertEqual(capture.catch_up(st), {"records": 0, "entries": 0, "bytes": 0})
        st = capture.capture_session(self.payload(sid))
        self.assertEqual(st["offset"], 0)
        st = store.get_session({"session_id": "no-path-000001", "cwd": self.project})
        self.assertEqual(capture.catch_up(st)["records"], 0)
        self.assertIsNone(capture.handle_stop(self.payload(sid)))
        self.assertIsNone(capture.handle_session_end(self.payload(sid)))

    def test_alarm_at_random_points_never_duplicates(self):
        """SIGALRM-raised exceptions at arbitrary points (as main.py does)
        must leave a consistent store: no lost or duplicated entries."""
        sid = "sess-alarm-0001"
        n = 1500
        # Create the session first, so the alarm never interrupts the git
        # subprocess that store.get_session runs for a new session.
        store.save_session(store.get_session(self.payload(sid)))
        self.write(sid, [user("m msg-%d " % i + "q" * 300) for i in range(n)])

        class Deadline(Exception):
            pass

        armed = [False]

        def on_alarm(signum, frame):
            if armed[0]:
                raise Deadline()

        old = signal.signal(signal.SIGALRM, on_alarm)
        old_batch = capture.BATCH_RECORDS
        capture.BATCH_RECORDS = 20          # many commit points to land between
        rnd = random.Random(7)
        interrupted = 0
        try:
            for attempt in range(1000):
                try:
                    try:
                        armed[0] = True
                        signal.setitimer(signal.ITIMER_REAL, 0.0003 + rnd.random() * 0.003 + attempt * 0.0001)
                        capture.capture_session(self.payload(sid))
                    finally:
                        armed[0] = False
                        signal.setitimer(signal.ITIMER_REAL, 0)
                except Deadline:
                    # Also catches an alarm that lands inside the finally
                    # above before `armed` is cleared (a test-harness race).
                    interrupted += 1
                st = self.state(sid)
                if st.get("offset") == os.path.getsize(self.tpath(sid)):
                    break
        finally:
            armed[0] = False
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
            capture.BATCH_RECORDS = old_batch
        self.assertGreater(interrupted, 3)
        st = self.state(sid)
        self.assertEqual(st["offset"], os.path.getsize(self.tpath(sid)))
        self.assertEqual(msg_numbers(self.log_text(sid)), list(range(n)))
        self.assertEqual(st["user_turns"], n)


class SnapshotAndSummaryTests(h.StoreCase):

    def snap_path(self, st, rel=None):
        return os.path.join(store.project_dir(st["slug"]), rel or st["snapshot"])

    def test_snapshot_roundtrip_replace_and_shrink(self):
        sid = "sess-snap-00001"
        self.write(sid, [user("a msg-1"), bookkeeping(size=5000)])
        with open(self.tpath(sid), "a") as f:
            f.write('{"type":"user","partial')       # partial line is copied too
        out = capture.handle_pre_compact(self.payload(sid))
        self.assertEqual(out, capture.PRECOMPACT_INSTRUCTIONS)
        st = self.state(sid)
        base = os.path.basename(st["log_file"])[:-3]
        self.assertEqual(st["snapshot"], os.path.join("snapshots", base + ".jsonl.gz"))
        raw = self.raw(sid)
        self.assertEqual(st["snapshot_source_bytes"], len(raw))
        with gzip.open(self.snap_path(st), "rb") as g:
            self.assertEqual(g.read(), raw)
        # Grows: replaced in place.
        self.append(sid, ['', h.dump(assistant("b msg-2"))])
        capture.handle_pre_compact(self.payload(sid))
        st2 = self.state(sid)
        self.assertEqual(st2["snapshot"], st["snapshot"])
        raw2 = self.raw(sid)
        with gzip.open(self.snap_path(st2), "rb") as g:
            self.assertEqual(g.read(), raw2)
        # Shrinks: the larger snapshot is kept; a numbered one is written.
        self.write(sid, [user("tiny")])
        capture.handle_pre_compact(self.payload(sid))
        st3 = self.state(sid)
        self.assertEqual(st3["snapshot"], os.path.join("snapshots", base + ".1.jsonl.gz"))
        with gzip.open(self.snap_path(st3, st["snapshot"]), "rb") as g:
            self.assertEqual(g.read(), raw2)
        with gzip.open(self.snap_path(st3), "rb") as g:
            self.assertEqual(g.read(), self.raw(sid))
        snaps = os.listdir(os.path.join(store.project_dir(st["slug"]), "snapshots"))
        self.assertEqual(sorted(snaps), sorted([base + ".jsonl.gz", base + ".1.jsonl.gz"]))

    def test_pre_compact_missing_transcript_and_failure(self):
        sid = "sess-snap-00002"
        self.assertEqual(capture.handle_pre_compact(self.payload(sid)),
                         capture.PRECOMPACT_INSTRUCTIONS)
        self.assertIsNone(self.state(sid).get("snapshot"))
        # A failing snapshot still returns the instructions.
        self.write(sid, [user("x")])
        orig = capture._snapshot
        capture._snapshot = lambda st: 1 / 0
        try:
            self.assertEqual(capture.handle_pre_compact(self.payload(sid)),
                             capture.PRECOMPACT_INSTRUCTIONS)
        finally:
            capture._snapshot = orig
        errors = store.read_text(os.path.join(store.plugin_dir(), "errors.log"))
        self.assertIn("ZeroDivisionError", errors)

    def test_post_compact(self):
        sid = "sess-post-00001"
        self.write(sid, [user("x msg-1")])
        self.assertIsNone(capture.handle_post_compact(dict(
            self.payload(sid), trigger="manual", compact_summary="Summary body ONE")))
        st = self.state(sid)
        base = os.path.basename(st["log_file"])[:-3]
        rel = os.path.join("summaries", base + "_1.md")
        self.assertEqual(st["compactions"], 1)
        self.assertEqual(st["summaries"], [rel])
        self.assertTrue(st["pending_compact"])
        text = store.read_text(os.path.join(store.project_dir(st["slug"]), rel))
        self.assertIn(sid, text)
        self.assertIn("Trigger: manual", text)
        self.assertIn("Summary body ONE", text)
        # Empty summary: count it, no file.
        capture.handle_post_compact(dict(self.payload(sid), trigger="auto", compact_summary=""))
        st = self.state(sid)
        self.assertEqual(st["compactions"], 2)
        self.assertEqual(st["summaries"], [rel])
        self.assertFalse(os.path.exists(os.path.join(
            store.project_dir(st["slug"]), "summaries", base + "_2.md")))
        capture.handle_post_compact(dict(self.payload(sid), trigger="auto", compact_summary="THREE"))
        st = self.state(sid)
        self.assertEqual(st["compactions"], 3)
        self.assertEqual(st["summaries"][-1], os.path.join("summaries", base + "_3.md"))
        self.assertEqual(msg_numbers(self.log_text(sid)), [1])


WORKER = r"""
import os, sys, time
sys.path.insert(0, %(scripts)r)
from ctxkeeper import capture
payload = {"session_id": %(sid)r, "transcript_path": %(tpath)r, "cwd": %(cwd)r}
end = time.time() + %(secs)r
while time.time() < end:
    capture.capture_session(payload)
capture.capture_session(payload)
"""


class ConcurrencyTests(h.StoreCase):

    def test_two_processes_same_session(self):
        sid = "sess-conc-00001"
        self.write(sid, [user("m msg-%d" % i) for i in range(200)])
        code = WORKER % {"scripts": h.SCRIPTS, "sid": sid, "tpath": self.tpath(sid),
                         "cwd": self.project, "secs": 1.5}
        procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(2)]
        n = 200
        deadline = time.time() + 1.2
        while time.time() < deadline:
            self.append(sid, [user("m msg-%d " % i + "z" * 500) for i in range(n, n + 25)])
            n += 25
            time.sleep(0.01)
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0)
        capture.capture_session(self.payload(sid))
        log = self.log_text(sid)
        self.assertEqual(msg_numbers(log), list(range(n)))
        self.assertEqual(log.count("# Session "), 1)
        self.assertEqual(self.state(sid)["user_turns"], n)
        # Every entry is intact: heading followed by its own body.
        for chunk in log.split("\n### ")[1:]:
            head, body = chunk.split("\n", 1)
            self.assertTrue(head.endswith(" user"), head)
            self.assertRegex(body, r"^m msg-\d+( z+)?\n*$")

    def test_sweep_catches_up_lagging_session(self):
        a, b, gone = "aaaa0001-sweep", "bbbb0001-sweep", "cccc0001-sweep"
        self.write(a, [user("a msg-1")])
        self.write(b, [user("b msg-1")])
        self.write(gone, [user("g msg-1")])
        for s in (a, b, gone):
            capture.capture_session(self.payload(s))
        # b keeps writing after its last hook (crashed); gone's file disappears.
        self.append(b, [assistant("b msg-2"), user("b msg-3")])
        self.append(a, [user("a msg-2")])
        os.remove(self.tpath(gone))
        slug = self.state(a)["slug"]
        capture.sweep(slug, exclude_session_id=a)
        self.assertEqual(msg_numbers(self.log_text(b)), [1, 2, 3])
        self.assertEqual(self.state(b)["offset"], os.path.getsize(self.tpath(b)))
        self.assertEqual(msg_numbers(self.log_text(a)), [1])     # excluded
        self.assertEqual(self.state(b)["user_turns"], 2)
        capture.sweep("no-such-slug")                             # never raises
        capture.sweep(slug, budget_s=0)                           # no time: no-op


class FileModeTests(h.StoreCase):

    def test_private_modes(self):
        old = os.umask(0o077)
        try:
            sid = "sess-modes-0001"
            self.write(sid, [user("x msg-1"), tool_use("Write", {"file_path": "/a", "content": ""})])
            capture.capture_session(self.payload(sid))
            capture.handle_pre_compact(self.payload(sid))
            capture.handle_post_compact(dict(self.payload(sid), trigger="auto",
                                             compact_summary="sum"))
        finally:
            os.umask(old)
        root = store.root()
        seen_files = 0
        for dirpath, dirnames, filenames in os.walk(root):
            self.assertEqual(stat.S_IMODE(os.stat(dirpath).st_mode), 0o700, dirpath)
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600, p)
                seen_files += 1
        self.assertGreaterEqual(seen_files, 5)   # log, uuids, session, snapshot, summary, lock


if __name__ == "__main__":
    unittest.main()
