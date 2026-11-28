import os
import subprocess
import sys
import time
import unittest

from helpers_index import SCRIPTS, StoreTestCase, index, store

DAY = 86400
JAN1 = 1767225600  # 2026-01-01T00:00:00Z


def _bytes(path):
    with open(path, "rb") as f:
        return f.read()


class ScanStateTests(StoreTestCase):

    def test_full_front_matter(self):
        self.state_file("storage-layout", topic="Storage layout", status="current",
                        updated="2026-11-25", tags="[storage, design]",
                        last_decision="Index is generated", body="Current position.")
        [e] = index.scan_state(self.pdir)
        self.assertEqual(e["path"], "state/storage-layout.md")
        self.assertEqual(e["topic"], "Storage layout")
        self.assertEqual(e["tags"], ["storage", "design"])
        self.assertEqual(e["status"], "current")
        self.assertEqual(e["updated"], "2026-11-25")
        self.assertEqual(e["last_decision"], "Index is generated")
        self.assertEqual(e["body"], "Current position.")
        self.assertEqual(e["superseded_by"], "")

    def test_no_front_matter_defaults(self):
        self.write("state/my-cool-topic.md", "Just a body.\n", mtime=JAN1 + 3600)
        [e] = index.scan_state(self.pdir)
        self.assertEqual(e["topic"], "my cool topic")
        self.assertEqual(e["status"], "current")
        self.assertEqual(e["updated"], "2026-01-01")
        self.assertEqual(e["tags"], [])
        self.assertEqual(e["body"], "Just a body.")

    def test_missing_keys_and_unknown_status(self):
        self.write("state/a.md", "---\nstatus: banana\n---\nx\n", mtime=JAN1)
        self.write("state/b.md", "---\n---\ny\n", mtime=JAN1)
        self.write("state/c.md", "---\nunterminated: front matter\nbody\n", mtime=JAN1)
        entries = index.scan_state(self.pdir)
        self.assertEqual([e["path"] for e in entries], ["state/a.md", "state/b.md", "state/c.md"])
        for e in entries:
            self.assertEqual(e["status"], "current")
            self.assertEqual(e["updated"], "2026-01-01")

    def test_upper_case_values(self):
        self.write("state/x.md", "---\nTOPIC: Loud\nStatus: SUPERSEDED\nSuperseded_By: state/y.md\n---\nb\n")
        [e] = index.scan_state(self.pdir)
        self.assertEqual(e["topic"], "Loud")
        self.assertEqual(e["status"], "superseded")
        self.assertEqual(e["superseded_by"], "state/y.md")

    def test_old_file_is_not_stale(self):
        self.write("state/ancient.md", "---\ntopic: Ancient\n---\nb\n", mtime=JAN1 - 3000 * DAY)
        [e] = index.scan_state(self.pdir)
        self.assertEqual(e["status"], "current")

    def test_ignores_symlinks_dotfiles_subfolders_and_temp_files(self):
        self.write("state/real.md", "b\n")
        self.write("state/.hidden.md", "b\n")
        self.write("state/sub/nested.md", "b\n")
        self.write("state/notes.txt", "b\n")
        self.write("state/real.md.tmp.123.456", "b\n")
        outside = os.path.join(self.tmp, "outside.md")
        with open(outside, "w") as f:
            f.write("secret\n")
        os.symlink(outside, os.path.join(self.pdir, "state", "link.md"))
        os.makedirs(os.path.join(self.pdir, "state", "dir.md"))
        self.write("decisions/2026-01-01-ok.md", "d\n")
        os.symlink(outside, os.path.join(self.pdir, "decisions", "2026-01-02-link.md"))
        self.write("decisions/.2026-01-03-hidden.md", "d\n")
        self.assertEqual([e["path"] for e in index.scan_state(self.pdir)], ["state/real.md"])
        self.assertEqual([d["path"] for d in index.scan_decisions(self.pdir)],
                         ["decisions/2026-01-01-ok.md"])

    def test_missing_folders(self):
        self.assertEqual(index.scan_state(os.path.join(self.tmp, "nope")), [])
        self.assertEqual(index.scan_decisions(os.path.join(self.tmp, "nope")), [])


class ScanDecisionTests(StoreTestCase):

    def test_full(self):
        self.decision_file("2026-11-25-generated-index", body="Detail.", date="2026-11-25",
                           topic="Storage layout", decision="Index is generated",
                           replaces="Hand-maintained INDEX.md", why="Lost updates",
                           state="state/storage-layout.md")
        [d] = index.scan_decisions(self.pdir)
        self.assertEqual(d["path"], "decisions/2026-11-25-generated-index.md")
        self.assertEqual(d["date"], "2026-11-25")
        self.assertEqual(d["decision"], "Index is generated")
        self.assertEqual(d["replaces"], "Hand-maintained INDEX.md")
        self.assertEqual(d["why"], "Lost updates")
        self.assertEqual(d["state"], "state/storage-layout.md")
        self.assertEqual(d["body"], "Detail.")

    def test_date_from_name_then_mtime(self):
        self.write("decisions/2026-03-04-foo.md", "\n\n  First real line  \nsecond\n")
        self.write("decisions/no-date.md", "---\ntopic: T\n---\nUse X\n", mtime=JAN1 + 5)
        by_path = {d["path"]: d for d in index.scan_decisions(self.pdir)}
        self.assertEqual(by_path["decisions/2026-03-04-foo.md"]["date"], "2026-03-04")
        self.assertEqual(by_path["decisions/2026-03-04-foo.md"]["decision"], "First real line")
        self.assertEqual(by_path["decisions/no-date.md"]["date"], "2026-01-01")
        self.assertEqual(by_path["decisions/no-date.md"]["decision"], "Use X")


class RebuildTests(StoreTestCase):

    def populate(self):
        self.state_file("storage-layout", topic="Storage layout", updated="2026-11-25",
                        tags="[storage, design]", last_decision="Generated index",
                        body="Current storage body.")
        self.state_file("alpha", topic="Alpha", updated="2026-11-25", body="alpha body")
        self.state_file("api", topic="API", updated="2026-11-20", body="api body")
        self.state_file("old-layout", topic="Old layout", status="superseded",
                        updated="2026-11-20", tags="[storage]",
                        superseded_by="state/storage-layout.md", reason="Replaced by generation",
                        body="OLD BODY")
        self.state_file("retired", topic="Retired", status="archived", updated="2026-10-01",
                        reason="No longer relevant", body="ARCHIVED BODY")
        self.write("state/loose-notes.md", "No front matter here.\n", mtime=JAN1)
        self.decision_file("2026-11-25-generated-index", body="Longer detail.",
                           date="2026-11-25", topic="Storage layout",
                           decision="Index is generated from front matter",
                           replaces="Hand-maintained INDEX.md",
                           why="Parallel sessions could lose index updates",
                           state="state/storage-layout.md")
        self.decision_file("2026-11-01-api", date="2026-11-01", topic="API", decision="Use REST")
        self.decision_file("2026-11-10-mid", date="2026-11-10", topic="API", decision="Paginate")

    def test_index_content_and_order(self):
        self.populate()
        self.assertTrue(index.rebuild(self.slug))
        text = self.read("INDEX.md")
        lines = text.splitlines()
        self.assertEqual(lines[0], "# Context index: " + self.slug)  # no session: slug fallback
        self.assertIn("Do not edit", lines[1])
        cur = lines.index("## State: current (4)")
        old = lines.index("## State: superseded or archived (2)")
        dec = lines.index("## Decisions (3, newest first; detail in decisions.md)")
        ses = lines.index("## Sessions (0, newest first)")
        self.assertEqual(lines[cur + 1:old - 1], [
            "- state/alpha.md | Alpha | current | updated 2026-11-25",
            "- state/storage-layout.md | Storage layout | tags: storage, design | current"
            " | last decision: Generated index | updated 2026-11-25",
            "- state/api.md | API | current | updated 2026-11-20",
            "- state/loose-notes.md | loose notes | current | updated 2026-01-01",
        ])
        self.assertEqual(lines[old + 1:dec - 1], [
            "- state/old-layout.md | Old layout | tags: storage | superseded by"
            " state/storage-layout.md | reason: Replaced by generation | updated 2026-11-20",
            "- state/retired.md | Retired | archived | reason: No longer relevant"
            " | updated 2026-10-01",
        ])
        self.assertEqual(lines[dec + 1:ses - 1], [
            "- 2026-11-25 | Storage layout | Index is generated from front matter"
            " | replaces: Hand-maintained INDEX.md | decisions/2026-11-25-generated-index.md",
            "- 2026-11-10 | API | Paginate | decisions/2026-11-10-mid.md",
            "- 2026-11-01 | API | Use REST | decisions/2026-11-01-api.md",
        ])
        self.assertEqual(lines[ses + 1], "(none)")
        self.assertNotIn("OLD BODY", text)

    def test_empty_sections(self):
        self.assertTrue(index.rebuild(self.slug))
        text = self.read("INDEX.md")
        self.assertEqual(text.count("(none)"), 4)
        self.assertIn("(none)", self.read("decisions.md"))

    def test_decisions_md(self):
        self.populate()
        index.rebuild(self.slug)
        text = self.read("decisions.md")
        self.assertIn("Generated", text.splitlines()[1])
        self.assertIn("Do not edit", text.splitlines()[1])
        first = text.index("## 2026-11-25 · Storage layout")
        mid = text.index("## 2026-11-10 · API")
        last = text.index("## 2026-11-01 · API")
        self.assertLess(first, mid)
        self.assertLess(mid, last)
        block = text[first:mid]
        self.assertIn("**Decision:** Index is generated from front matter", block)
        self.assertIn("**Replaces:** Hand-maintained INDEX.md", block)
        self.assertIn("**Why:** Parallel sessions could lose index updates", block)
        self.assertIn("**State file:** state/storage-layout.md", block)
        self.assertIn("Longer detail.", block)
        self.assertIn("Source: decisions/2026-11-25-generated-index.md", block)
        block2 = text[mid:last]
        self.assertIn("**Decision:** Paginate", block2)
        self.assertNotIn("**Replaces:**", block2)
        self.assertNotIn("**Why:**", block2)
        self.assertNotIn("**State file:**", block2)

    def test_deterministic_and_no_needless_rewrite(self):
        self.populate()
        self.new_session(user_turns=3)
        index.rebuild(self.slug)
        paths = [os.path.join(self.pdir, n) for n in ("INDEX.md", "decisions.md")]
        first = [_bytes(p) for p in paths]
        for p in paths:
            os.utime(p, (JAN1, JAN1))
        time.sleep(0.01)
        self.assertTrue(index.rebuild(self.slug))
        self.assertEqual([_bytes(p) for p in paths], first)
        for p in paths:
            self.assertEqual(os.stat(p).st_mtime, JAN1)
        # a real change is written
        self.state_file("new", topic="New", updated="2026-11-26")
        index.rebuild(self.slug)
        self.assertNotEqual(os.stat(paths[0]).st_mtime, JAN1)
        self.assertEqual(os.stat(paths[1]).st_mtime, JAN1)  # decisions unchanged

    def test_pipes_and_newlines_cannot_break_lines(self):
        self.state_file("evil", topic="A | B", updated="2026-11-25",
                        last_decision="x | y | z", tags="[a|b, c]")
        self.decision_file("2026-11-25-evil", date="2026-11-25", topic="T|U",
                           decision="d1 | d2", replaces="r|s")
        # a decision whose only content is a body: first line becomes the decision
        self.write("decisions/2026-11-24-body.md", "line one | pipe\nline two\n")
        index.rebuild(self.slug)
        lines = self.read("INDEX.md").splitlines()
        evil = [ln for ln in lines if ln.startswith("- state/evil.md")]
        self.assertEqual(len(evil), 1)
        self.assertEqual(len(evil[0].split(" | ")), 6)
        dec = [ln for ln in lines if "decisions/2026-11-25-evil.md" in ln]
        self.assertEqual(len(dec), 1)
        self.assertEqual(len(dec[0].split(" | ")), 5)
        body = [ln for ln in lines if "decisions/2026-11-24-body.md" in ln]
        self.assertEqual(len(body), 1)
        self.assertIn("line one / pipe", body[0])
        self.assertNotIn("line two", body[0])
        # one_line also flattens multi-line values given directly
        self.assertNotIn("\n", index.state_line({
            "path": "state/x.md", "topic": "a\nb", "tags": ["t\nu"], "status": "current",
            "last_decision": "l\r\nm", "superseded_by": "", "reason": "", "updated": "d"}))

    def test_sessions_section(self):
        self.new_session("s-old", user_turns=5, compactions=0, started_at="2026-11-20T10:00:00Z",
                         last_ts="2026-11-20T11:00:00Z", log_file="log/2026-11-20_s-old.md",
                         first_prompt='Fix the | bug "now"')
        self.new_session("s-new", user_turns=42, compactions=2,
                         started_at="2026-11-25T10:00:00Z", last_ts="2026-11-26T01:00:00Z",
                         log_file="log/2026-11-25_s-new.md", first_prompt="Design storage",
                         snapshot="snapshots/2026-11-25_s-new.jsonl.gz",
                         summaries=["summaries/2026-11-25_s-new_1.md",
                                    "summaries/2026-11-25_s-new_2.md"])
        self.new_session("s-empty", user_turns=0, compactions=0)
        self.new_session("s-compacted-only", user_turns=0, compactions=1,
                         started_at="2026-11-01T00:00:00Z", last_ts="2026-11-01T00:00:00Z",
                         log_file="log/2026-11-01_s-compac.md")
        index.rebuild(self.slug)
        lines = self.read("INDEX.md").splitlines()
        self.assertEqual(lines[0], "# Context index: " + os.path.realpath(self.project))
        i = lines.index("## Sessions (3, newest first)")
        self.assertEqual(lines[i + 1],
                         '- log/2026-11-25_s-new.md | 2026-11-25 to 2026-11-26 | 42 user turns'
                         ' | compactions: 2 | "Design storage" | snapshot:'
                         ' snapshots/2026-11-25_s-new.jsonl.gz | summaries:'
                         ' 2, latest summaries/2026-11-25_s-new_2.md')
        self.assertEqual(lines[i + 2],
                         '- log/2026-11-20_s-old.md | 2026-11-20 | 5 user turns | compactions: 0'
                         ' | "Fix the / bug "now""')
        self.assertTrue(lines[i + 3].startswith("- log/2026-11-01_s-compac.md | 2026-11-01 | 0 user"))
        self.assertNotIn("s-empty", "\n".join(lines))

    def test_rebuild_returns_false_when_lock_held_by_other_process(self):
        lock_path = os.path.join(store.plugin_dir(), "locks",
                                 store.safe_name("project-" + self.slug, 120) + ".lock")
        store.ensure_dir(os.path.dirname(lock_path))
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,os,sys\n"
             "fd=os.open(sys.argv[1], os.O_CREAT|os.O_RDWR, 0o600)\n"
             "fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "print('ready', flush=True)\n"
             "sys.stdin.read()\n", lock_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, universal_newlines=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "ready")
            self.state_file("x", topic="X")
            self.assertFalse(index.rebuild(self.slug, lock_timeout=0.2))
            self.assertFalse(os.path.exists(os.path.join(self.pdir, "INDEX.md")))
        finally:
            holder.stdin.close()
            holder.wait(5)
            holder.stdout.close()
        self.assertTrue(index.rebuild(self.slug))
        self.assertTrue(os.path.exists(os.path.join(self.pdir, "INDEX.md")))

    def test_parallel_rebuilds_while_files_are_added(self):
        self.new_session(user_turns=1)
        pdir = self.pdir
        index_path = os.path.join(pdir, "INDEX.md")
        script = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                  "from ctxkeeper import index\n"
                  "for _ in range(5):\n"
                  "    index.rebuild(sys.argv[2], lock_timeout=10)\n")
        procs = [subprocess.Popen([sys.executable, "-c", script, SCRIPTS, self.slug],
                                  env=dict(os.environ)) for _ in range(8)]
        n_files = 0
        bad = []
        deadline = time.time() + 60
        while time.time() < deadline:
            if n_files < 60:
                self.state_file("topic-%03d" % n_files, topic="Topic %d" % n_files,
                                updated="2026-11-%02d" % (1 + n_files % 28))
                self.decision_file("2026-11-25-d%03d" % n_files, date="2026-11-25",
                                   decision="decision %d" % n_files)
                n_files += 1
            if os.path.exists(index_path):
                text = store.read_text(index_path)
                if not self._complete(text):
                    bad.append(text)
            time.sleep(0.002)
            if n_files >= 60 and all(p.poll() is not None for p in procs):
                break
        for p in procs:
            self.assertEqual(p.wait(30), 0)
        self.assertEqual(bad, [])
        self.assertTrue(index.rebuild(self.slug))
        text = store.read_text(index_path)
        self.assertTrue(self._complete(text))
        self.assertIn("## State: current (%d)" % n_files, text)
        self.assertIn("## Decisions (%d," % n_files, text)
        self.assertEqual(sum(1 for ln in text.splitlines() if ln.startswith("- state/")), n_files)
        stray = [n for n in os.listdir(pdir) if ".tmp." in n]
        self.assertEqual(stray, [])

    @staticmethod
    def _complete(text):
        return (text.startswith("# Context index: ") and text.endswith("\n")
                and "## State: current (" in text and "## Sessions (" in text
                and "## Decisions (" in text and "## State: superseded or archived (" in text)


class PostWriteTests(StoreTestCase):

    def post(self, file_path, session_id=None, cwd=None):
        return index.handle_post_write({
            "tool_name": "Write", "tool_input": {"file_path": file_path},
            "cwd": cwd or self.project, "session_id": session_id or self.session_id})

    def test_outside_store_fast_path(self):
        self.new_session()
        pdir = self.pdir
        self.assertIsNone(self.post(os.path.join(self.project, "README.md")))
        self.assertIsNone(self.post("relative/file.md"))
        self.assertIsNone(self.post(os.path.join(pdir, "INDEX.md")))
        self.assertIsNone(self.post(os.path.join(pdir, "log", "x.md")))
        self.assertIsNone(self.post(os.path.join(store.plugin_dir(), "state", "x.md")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "INDEX.md")))

    def test_dotdot_path_is_not_inside(self):
        self.new_session()
        pdir = self.pdir
        escape = os.path.join(pdir, "state", "..", "..", "..", "myproject", "x.md")
        self.assertIsNone(self.post(escape))
        self.assertFalse(os.path.exists(os.path.join(pdir, "INDEX.md")))
        # `..` that stays inside the store still counts
        inside = os.path.join(pdir, "log", "..", "state", "y.md")
        self.state_file("y", topic="Y")
        self.assertIsNone(self.post(inside))
        self.assertTrue(os.path.exists(os.path.join(pdir, "INDEX.md")))

    def test_symlink_out_of_store_is_ignored(self):
        self.new_session()
        pdir = self.pdir
        os.symlink(self.project, os.path.join(pdir, "state", "linkdir"))
        self.assertIsNone(self.post(os.path.join(pdir, "state", "linkdir", "x.md")))
        target = os.path.join(self.project, "target.md")
        with open(target, "w"):
            pass
        os.symlink(target, os.path.join(pdir, "decisions", "2026-01-01-link.md"))
        self.assertIsNone(self.post(os.path.join(pdir, "decisions", "2026-01-01-link.md")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "INDEX.md")))

    def test_relative_path_joined_to_cwd(self):
        self.new_session()
        self.state_file("rel", topic="Rel")
        self.post("state/rel.md", cwd=self.pdir)
        self.assertIn("state/rel.md", self.read("INDEX.md"))

    def test_inside_store_rebuilds_and_resets_owner_only(self):
        mine = self.new_session(user_turns=20, distill_turn=3, nudge_interval=32)
        other = self.new_session("other-session", user_turns=11, distill_turn=1,
                                 nudge_interval=16)
        # a session belonging to a different project
        os.environ["CLAUDE_PROJECT_DIR"] = os.path.join(self.tmp, "elsewhere")
        os.makedirs(os.environ["CLAUDE_PROJECT_DIR"])
        foreign = store.get_session({"session_id": "foreign", "cwd": self.tmp})
        foreign.update(user_turns=9, distill_turn=0, nudge_interval=64)
        store.save_session(foreign)
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        path = self.state_file("storage", topic="Storage", updated="2026-11-25")
        self.assertIsNone(self.post(path, session_id=mine["session_id"]))
        self.assertIn("state/storage.md | Storage", self.read("INDEX.md"))
        st = store.load_session(mine["session_id"])
        self.assertEqual((st["distill_turn"], st["nudge_interval"]), (20, 8))
        st = store.load_session(other["session_id"])
        self.assertEqual((st["distill_turn"], st["nudge_interval"]), (1, 16))
        # the foreign session writes into our project: index rebuilt, its own state untouched
        self.decision_file("2026-11-25-x", date="2026-11-25", decision="X")
        self.post(os.path.join(self.pdir, "decisions", "2026-11-25-x.md"), session_id="foreign")
        self.assertIn("decisions/2026-11-25-x.md", self.read("INDEX.md"))
        st = store.load_session("foreign")
        self.assertEqual((st["distill_turn"], st["nudge_interval"]), (0, 64))

    def test_bad_payloads(self):
        self.assertIsNone(index.handle_post_write({}))
        self.assertIsNone(index.handle_post_write({"tool_input": "x"}))
        self.assertIsNone(index.handle_post_write({"tool_input": {"file_path": None}}))
        self.assertIsNone(index.handle_post_write({"tool_input": {"file_path": "a\x00b"}}))
        self.assertIsNone(index.handle_post_write(None))


if __name__ == "__main__":
    unittest.main()
