import os
import unittest

from helpers_index import StoreTestCase, index, recall, store


def header_for(test, state):
    return recall.HEADER.format(pdir=store.project_dir(state["slug"]),
                                project_root=state["project_root"])


class RecallTextTests(StoreTestCase):

    def test_empty_store(self):
        out = recall.handle_session_start(self.payload(source="startup"))
        st = store.load_session(self.session_id)
        self.assertLess(len(out), 1500)
        self.assertTrue(out.startswith(header_for(self, st)))
        self.assertIn(recall.EMPTY_STORE, out)
        self.assertTrue(out.endswith(recall.CLOSING))
        self.assertNotIn("## Index", out)
        self.assertNotIn("Compaction just ran", out)
        # rebuild ran
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "INDEX.md")))

    def test_empty_store_compact_still_has_compact_block(self):
        out = recall.handle_session_start(self.payload(source="compact"))
        self.assertIn(recall.COMPACT_INTRO, out)
        self.assertIn(recall.EMPTY_STORE, out)
        self.assertTrue(out.endswith(recall.CLOSING))

    def populate(self):
        self.state_file("storage", topic="Storage layout", updated="2026-11-25",
                        body="Storage body: files under ~/claude-context.")
        self.state_file("api", topic="API shape", updated="2026-11-20", body="API body: REST.")
        self.state_file("old", topic="Old storage", status="superseded",
                        superseded_by="state/storage.md", reason="replaced",
                        body="SUPERSEDED BODY TEXT")
        self.state_file("gone", topic="Gone", status="archived", body="ARCHIVED BODY TEXT")
        for i in range(7):
            self.decision_file("2026-11-%02d-d%d" % (10 + i, i), date="2026-11-%02d" % (10 + i),
                               topic="T", decision="decision number %d" % i)

    def test_populated_store(self):
        self.populate()
        self.new_session(user_turns=5, log_file="log/2026-11-25_me.md")
        self.new_session("other-1", user_turns=4, log_file="log/2026-11-01_other-1.md",
                         started_at="2026-11-01T00:00:00Z", last_ts="2026-11-01T01:00:00Z")
        out = recall.handle_session_start(self.payload(source="startup"))
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        self.assertNotIn(recall.EMPTY_STORE, out)
        self.assertIn("## Index", out)
        self.assertIn("- state/storage.md | Storage layout | current | updated 2026-11-25", out)
        self.assertIn("- state/api.md | API shape", out)
        self.assertIn("(2 superseded or archived state files are listed in INDEX.md", out)
        self.assertNotIn("state/old.md", out)
        self.assertNotIn("SUPERSEDED BODY TEXT", out)
        self.assertNotIn("ARCHIVED BODY TEXT", out)
        # 5 newest decisions only
        for i in range(2, 7):
            self.assertIn("decision number %d" % i, out)
        self.assertNotIn("decision number 1", out)
        self.assertNotIn("decision number 0", out)
        # other session listed, current session not
        self.assertIn("log/2026-11-01_other-1.md", out)
        self.assertNotIn("log/2026-11-25_me.md", out)
        # bodies, newest first
        cs = out.index("## Current state")
        a = out.index("### state/storage.md: Storage layout (updated 2026-11-25)")
        b = out.index("### state/api.md: API shape (updated 2026-11-20)")
        self.assertLess(cs, a)
        self.assertLess(a, b)
        self.assertIn("Storage body: files under ~/claude-context.", out)
        self.assertIn("API body: REST.", out)
        self.assertNotIn("Not loaded", out)
        self.assertTrue(out.endswith(recall.CLOSING))

    def test_no_superseded_line_when_none(self):
        self.state_file("only", topic="Only")
        out = recall.handle_session_start(self.payload())
        self.assertNotIn("superseded or archived", out)

    def test_long_body_truncated(self):
        self.state_file("big", topic="Big", body="x" * 5000)
        out = recall.handle_session_start(self.payload())
        self.assertIn(recall.BODY_TRUNCATED, out)
        self.assertNotIn("x" * 1501, out)
        self.assertIn("x" * 1500, out)

    def test_compact_block_only_for_compact(self):
        self.populate()
        self.new_session(snapshot="snapshots/2026-11-25_sess-aaa.jsonl.gz",
                         summaries=["summaries/2026-11-25_sess-aaa_1.md",
                                    "summaries/2026-11-25_sess-aaa_2.md"],
                         log_file="log/2026-11-25_sess-aaa.md")
        for source in ("startup", "resume", "clear", "fork"):
            out = recall.handle_session_start(self.payload(source=source))
            self.assertNotIn("Compaction just ran", out, source)
        out = recall.handle_session_start(self.payload(source="compact"))
        self.assertIn(recall.COMPACT_INTRO, out)
        self.assertIn("- this session's raw log: log/2026-11-25_sess-aaa.md", out)
        self.assertIn("saved compaction summaries: summaries/2026-11-25_sess-aaa_N.md", out)
        self.assertNotIn("_1.md", out)
        # The gzip snapshot is deliberately not offered: the model cannot read
        # it with Read or Grep and would reach for Bash, which prompts the user.
        self.assertNotIn(".jsonl.gz", out)
        self.assertIn(recall.COMPACT_OUTRO, out)
        # order: header, compact block, index
        self.assertLess(out.index(recall.COMPACT_INTRO), out.index("## Index"))

    def test_compact_block_omits_unknown_files_and_relativizes_absolute(self):
        st = self.new_session(snapshot=None, summaries=[],
                              log_file=os.path.join(self.pdir, "log", "abs.md"))
        out = recall.build_recall(store.load_session(st["session_id"]), "compact")
        self.assertIn("- this session's raw log: log/abs.md", out)
        self.assertIn("saved compaction summaries: summaries/abs_N.md", out)
        self.assertNotIn("transcript snapshot:", out)

    def big_store(self, n=200, size=20000):
        for i in range(n):
            self.state_file("topic-%03d" % i, topic="Topic number %d with a longish name" % i,
                            updated="2026-%02d-%02d" % (1 + i % 12, 1 + i % 28),
                            tags="[alpha, beta, gamma]",
                            last_decision="Some decision text that is moderately long %d" % i,
                            body=("body %d " % i) + "y" * size)
        for i in range(20):
            self.decision_file("2026-11-%02d-d%d" % (1 + i, i), date="2026-11-%02d" % (1 + i),
                               topic="Topic", decision="A decision with some words %d" % i,
                               replaces="Something older %d" % i)
        for i in range(10):
            self.new_session("other-%d" % i, user_turns=3 + i, compactions=1,
                             log_file="log/2026-11-%02d_other-%d.md" % (1 + i, i),
                             first_prompt="A first prompt that goes on for a while %d" % i,
                             snapshot="snapshots/x_%d.jsonl.gz" % i,
                             summaries=["summaries/x_%d_1.md" % i])

    def test_hard_cap_startup(self):
        self.big_store()
        out = recall.handle_session_start(self.payload(source="startup"))
        st = store.load_session(self.session_id)
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        self.assertTrue(out.endswith(recall.CLOSING))
        self.assertTrue(out.startswith(header_for(self, st)))
        self.assertIn("Not loaded, read on demand: ", out)
        self.assertIn(" more", out.splitlines()[-2])  # list capped with "and N more"
        self.assertNotIn("Compaction just ran", out)

    def test_hard_cap_compact(self):
        self.big_store()
        self.new_session(snapshot="snapshots/me.jsonl.gz", summaries=["summaries/me_1.md"],
                         log_file="log/me.md")
        out = recall.handle_session_start(self.payload(source="compact"))
        st = store.load_session(self.session_id)
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        self.assertTrue(out.endswith(recall.CLOSING))
        self.assertTrue(out.startswith(header_for(self, st)))
        block = recall._compact_block(st, store.project_dir(st["slug"]))
        self.assertIn(block, out)
        self.assertIn("Not loaded, read on demand: ", out)

    def test_index_trimmed_before_header_and_more_line(self):
        # 60 current files with tiny bodies: index needs the 40 cap and the "more" line
        for i in range(60):
            self.state_file("t%02d" % i, topic="T%d" % i, updated="2026-01-%02d" % (1 + i % 28),
                            body="b")
        out = recall.build_recall(self.new_session(), "startup")
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        self.assertEqual(sum(1 for ln in out.splitlines() if ln.startswith("- state/")), 40)
        self.assertIn("(20 more in INDEX.md)", out)

    def test_huge_paths_still_capped(self):
        st = self.new_session()
        st = dict(st, project_root="/p" * 6000)
        out = recall.build_recall(st, "compact")
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        self.assertTrue(out.endswith(recall.CLOSING))

    def test_bodies_dropped_listed_in_not_loaded(self):
        for i in range(12):
            self.state_file("s%02d" % i, topic="S%d" % i, updated="2026-02-%02d" % (1 + i),
                            body="z" * 1400)
        out = recall.build_recall(self.new_session(), "startup")
        self.assertLessEqual(len(out), recall.MAX_RECALL_CHARS)
        loaded = [ln for ln in out.splitlines() if ln.startswith("### state/")]
        last = out.splitlines()[-2]
        self.assertTrue(last.startswith("Not loaded, read on demand: "))
        names = last[len("Not loaded, read on demand: "):].split(", ")
        self.assertEqual(len(loaded) + len(names), 12)
        # newest loaded first; not-loaded are the older ones
        self.assertTrue(loaded[0].startswith("### state/s11.md"))
        self.assertIn("state/s00.md", names)


class SessionStartTests(StoreTestCase):

    def test_pending_compact_cleared_and_saved(self):
        self.new_session(pending_compact=True)
        recall.handle_session_start(self.payload(source="compact"))
        self.assertIs(store.load_session(self.session_id)["pending_compact"], False)

    def test_capture_missing(self):
        self.block_capture()
        out = recall.handle_session_start(self.payload())
        self.assertTrue(out.endswith(recall.CLOSING))

    def test_capture_stub_called(self):
        def bump(state):
            state["user_turns"] = state.get("user_turns", 0) + 3
        cap = self.install_capture(catch_up=bump)
        recall.handle_session_start(self.payload())
        kinds = [c[0] for c in cap.calls]
        self.assertEqual(kinds, ["catch_up", "sweep"])
        self.assertEqual(cap.calls[1][2], self.session_id)  # exclude_session_id
        self.assertEqual(cap.calls[1][3], 1.0)
        self.assertEqual(store.load_session(self.session_id)["user_turns"], 3)

    def test_capture_stub_raises(self):
        def boom(*a):
            raise RuntimeError("capture broke")
        self.new_session(pending_compact=True)
        self.install_capture(catch_up=boom, sweep=boom)
        self.state_file("x", topic="X topic")
        out = recall.handle_session_start(self.payload())
        self.assertIn("X topic", out)
        self.assertIs(store.load_session(self.session_id)["pending_compact"], False)
        log = store.read_text(os.path.join(store.plugin_dir(), "errors.log"))
        self.assertIn("capture broke", log)


class NudgeTests(StoreTestCase):

    def test_should_nudge_truth_table(self):
        cases = [
            # (user_turns, distill_turn, last_nudge_turn, interval, expected)
            (0, 0, 0, 8, False),
            (7, 0, 0, 8, False),
            (8, 0, 0, 8, True),
            (8, 1, 0, 8, False),   # debt 7
            (16, 0, 8, 16, False),  # since_last 8 < 16
            (24, 0, 8, 16, True),
            (30, 25, 0, 8, False),  # debt 5
            (100, 0, 99, 8, False),
        ]
        for turns, distill, last, interval, expected in cases:
            st = {"user_turns": turns, "distill_turn": distill,
                  "last_nudge_turn": last, "nudge_interval": interval}
            self.assertIs(recall.should_nudge(st), expected, st)
        self.assertFalse(recall.should_nudge({}))
        self.assertTrue(recall.should_nudge({"user_turns": 8}))
        self.assertTrue(recall.should_nudge({"user_turns": "9", "nudge_interval": "x"}))

    def set_turns(self, n):
        st = store.load_session(self.session_id)
        st["user_turns"] = n
        store.save_session(st)

    def test_backoff_and_reset(self):
        self.new_session()
        pdir = store.project_dir(self.slug)
        expected = {}
        for turns in range(1, 200):
            self.set_turns(turns)
            out = recall.handle_user_prompt(self.payload(prompt="hi"))
            if out is not None:
                st = store.load_session(self.session_id)
                expected[turns] = st["nudge_interval"]
                self.assertTrue(out.startswith("<context-keeper>%d user turns" % turns))
                self.assertIn(pdir, out)
                self.assertTrue(out.endswith("</context-keeper>"))
        # nudges at 8 (interval->16), 24 (->32), 56 (->64), 120 (->64 capped), 184
        self.assertEqual(expected, {8: 16, 24: 32, 56: 64, 120: 64, 184: 64})
        # the model writes state: interval resets to 8 and debt to 0
        path = self.state_file("t", topic="T")
        index.handle_post_write({"tool_name": "Write", "tool_input": {"file_path": path},
                                 "cwd": self.project, "session_id": self.session_id})
        st = store.load_session(self.session_id)
        self.assertEqual((st["distill_turn"], st["nudge_interval"]), (199, 8))
        self.set_turns(206)
        self.assertIsNone(recall.handle_user_prompt(self.payload(prompt="hi")))
        self.set_turns(207)
        out = recall.handle_user_prompt(self.payload(prompt="hi"))
        self.assertTrue(out.startswith("<context-keeper>8 user turns"))

    def test_below_threshold_returns_none(self):
        self.new_session(user_turns=7)
        self.assertIsNone(recall.handle_user_prompt(self.payload(prompt="hi")))
        st = store.load_session(self.session_id)
        self.assertEqual((st["last_nudge_turn"], st["nudge_interval"]), (0, 8))

    def test_new_session_without_state(self):
        self.assertIsNone(recall.handle_user_prompt(self.payload(prompt="hi")))
        self.assertTrue(store.load_session(self.session_id).get("slug"))

    def test_catch_up_stub_counts_turns(self):
        def bump(state):
            state["user_turns"] = state.get("user_turns", 0) + 1
        cap = self.install_capture(catch_up=bump)
        self.new_session()
        outs = [recall.handle_user_prompt(self.payload(prompt="p")) for _ in range(8)]
        self.assertEqual(outs[:7], [None] * 7)
        self.assertIsNotNone(outs[7])
        self.assertEqual(len(cap.calls), 8)
        self.assertTrue(all(c[0] == "catch_up" for c in cap.calls))

    def test_capture_missing_and_raising(self):
        self.new_session(user_turns=8)
        self.block_capture()
        self.assertIsNotNone(recall.handle_user_prompt(self.payload(prompt="p")))

        def boom(state):
            raise ValueError("nope")
        self.install_capture(catch_up=boom)
        self.set_turns(24)
        self.assertIsNotNone(recall.handle_user_prompt(self.payload(prompt="p")))
        self.set_turns(25)
        self.assertIsNone(recall.handle_user_prompt(self.payload(prompt="p")))


if __name__ == "__main__":
    unittest.main()
