"""Tests for the scoped auto-approve (PreToolUse) boundary.

The property under test: the hook returns "allow" only for the narrow set of
paths inside the current session's project folder in the store, and prints
NOTHING for every other path, so the normal permission prompt is untouched
everywhere else. When in doubt it must stay silent (fail closed).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "context-keeper", "scripts")
sys.path.insert(0, SCRIPTS)

from ctxkeeper import approve, store  # noqa: E402


class ApproveBase(unittest.TestCase):
    SID = "sess-approve-0001"

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ck-approve-"))
        self.root = os.path.join(self.tmp, "claude-context")
        self.outside = os.path.join(self.tmp, "outside")
        self.cwd = os.path.join(self.tmp, "work")
        for d in (self.outside, self.cwd):
            os.makedirs(d)
        self._env = dict(os.environ)
        os.environ["CLAUDE_CONTEXT_DIR"] = self.root
        self.proj = "proj-12345678"
        self.other = "other-87654321"
        store.ensure_project(self.proj)
        store.ensure_project(self.other)
        store.ensure_plugin_dirs()
        store.save_session({"session_id": self.SID, "slug": self.proj, "project_root": self.cwd})
        store.save_session({"session_id": "sess-other", "slug": self.other, "project_root": self.outside})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def payload(self, tool, mode="default", cwd=None, sid=None, **tool_input):
        return {
            "session_id": self.SID if sid is None else sid, "hook_event_name": "PreToolUse",
            "cwd": self.cwd if cwd is None else cwd,
            "permission_mode": mode, "tool_name": tool, "tool_input": tool_input,
        }

    def allowed(self, payload):
        return approve.decide(payload) is not None

    def write(self, path, **kw):
        return self.allowed(self.payload("Write", file_path=path, content="x", **kw))

    def read(self, path, **kw):
        return self.allowed(self.payload("Read", file_path=path, **kw))


class WriteAllowed(ApproveBase):
    def test_write_state_md(self):
        self.assertTrue(self.write(self.p(self.proj, "state", "topic.md")))

    def test_edit_existing_state_md(self):
        path = self.p(self.proj, "state", "topic.md")
        open(path, "w").close()
        self.assertTrue(self.allowed(self.payload("Edit", file_path=path, old_string="a", new_string="b")))

    def test_write_decision_md(self):
        self.assertTrue(self.write(self.p(self.proj, "decisions", "2026-11-25-x.md")))

    def test_production_layout_under_home(self):
        # No override: the store is ~/claude-context. HOME points at the temp
        # dir so the real home is never touched.
        os.environ.pop("CLAUDE_CONTEXT_DIR")
        os.environ["HOME"] = self.tmp
        self.assertEqual(store.real_root(), self.root)
        self.assertTrue(self.write(self.p(self.proj, "state", "t.md")))
        self.assertTrue(self.read(self.p(self.proj, "INDEX.md")))
        self.assertFalse(self.write(os.path.join(self.tmp, "notes", "state", "t.md")))

    def test_store_root_is_symlink_both_spellings(self):
        real = os.path.join(self.tmp, "real-store")
        os.rename(self.root, real)
        os.symlink(real, self.root)
        self.assertTrue(self.write(self.p(self.proj, "state", "t.md")))
        self.assertTrue(self.write(os.path.join(real, self.proj, "state", "t.md")))


class WriteSilent(ApproveBase):
    def silent(self, path, **kw):
        self.assertFalse(self.write(path, **kw), path)

    def test_outside_store(self):
        self.silent(os.path.join(self.outside, "a.md"))
        self.silent(os.path.join(self.cwd, "state", "a.md"))
        self.silent("/etc/hosts")

    def test_other_projects_folder(self):
        self.silent(self.p(self.other, "state", "a.md"))
        self.assertFalse(self.read(self.p(self.other, "log", "a.md")))
        self.assertFalse(self.read(self.p(self.other, "INDEX.md")))
        # ...but that project's own session may use it
        self.assertTrue(self.write(self.p(self.other, "state", "a.md"), sid="sess-other"))

    def test_unknown_or_missing_session(self):
        target = self.p(self.proj, "state", "a.md")
        for sid in ("never-seen", "", "../../etc/passwd", "sess-approve-0001/../x"):
            self.assertFalse(self.write(target, sid=sid), sid)
        pl = self.payload("Write", file_path=target, content="x")
        for bad in (None, 5, ["x"], {"a": 1}):
            pl["session_id"] = bad
            self.assertFalse(self.allowed(pl))
        del pl["session_id"]
        self.assertFalse(self.allowed(pl))

    def test_session_state_with_hostile_slug(self):
        for slug in ("..", ".plugin", "../outside", "a/b", "", None, 7):
            store.save_session({"session_id": "sess-evil", "slug": slug})
            self.assertFalse(self.write(self.p(self.proj, "state", "a.md"), sid="sess-evil"), repr(slug))
            self.assertFalse(self.read(os.path.join(self.outside, "a.md"), sid="sess-evil"), repr(slug))

    def test_raw_log_not_writable(self):
        self.silent(self.p(self.proj, "log", "2026-11-25_abc.md"))

    def test_snapshots_and_summaries_not_writable(self):
        self.silent(self.p(self.proj, "snapshots", "a.md"))
        self.silent(self.p(self.proj, "summaries", "a.md"))

    def test_generated_files_not_writable(self):
        self.silent(self.p(self.proj, "INDEX.md"))
        self.silent(self.p(self.proj, "decisions.md"))

    def test_plugin_bookkeeping_not_writable(self):
        os.makedirs(self.p(".plugin", "state"), exist_ok=True)
        self.silent(self.p(".plugin", "sessions", "x.json"))
        self.silent(self.p(".plugin", "state", "x.md"))

    def test_store_root_file(self):
        self.silent(self.p("notes.md"))

    def test_non_markdown(self):
        self.silent(self.p(self.proj, "state", "run.sh"))
        self.silent(self.p(self.proj, "state", "topic.md.sh"))
        self.silent(self.p(self.proj, "state", "topic"))
        self.silent(self.p(self.proj, "state", "topic.MD"))

    def test_hidden_file_or_folder(self):
        self.silent(self.p(self.proj, "state", ".hidden.md"))
        self.silent(self.p(self.proj, "state", ".git", "x.md"))

    def test_any_dotdot_is_refused_even_when_it_stays_inside(self):
        self.silent(self.p(self.proj, "state", "..", "decisions", "2026-01-01-a.md"))
        self.silent(self.p(self.proj, "state", "..", "log", "x.md"))
        self.silent(self.p(self.proj, "state", "..", "..", "..", "outside", "x.md"))
        self.silent(self.p("..", "outside", "state", "x.md"))

    def test_ambiguous_spellings_refused(self):
        base = self.p(self.proj, "state")
        self.silent(base + "/./a.md")
        self.silent(base + "//a.md")
        self.silent(base + "/a.md/")
        self.silent("/" + self.p(self.proj, "state", "a.md"))  # leading //
        self.silent(base + "/")

    def test_relative_and_tilde_paths_refused(self):
        self.silent("state/topic.md", cwd=self.p(self.proj))
        self.silent("./state/topic.md", cwd=self.p(self.proj))
        os.environ.pop("CLAUDE_CONTEXT_DIR")
        os.environ["HOME"] = self.tmp
        self.silent("~/claude-context/%s/state/t.md" % self.proj)
        self.silent("~root/claude-context/%s/state/t.md" % self.proj)

    def test_prefix_collision(self):
        evil = self.root + "-evil"
        os.makedirs(os.path.join(evil, self.proj, "state"))
        self.silent(os.path.join(evil, self.proj, "state", "x.md"))
        os.makedirs(self.p(self.proj + "-evil", "state"))
        self.silent(self.p(self.proj + "-evil", "state", "x.md"))

    def test_symlink_elsewhere_pointing_into_store(self):
        """The reviewer's case: <dir>/L -> store project. `L/../x` and `L/state/x.md`
        must not be approved, because a tool may resolve them differently."""
        link = os.path.join(self.outside, "ctx")
        os.symlink(self.p(self.proj), link)
        self.silent(os.path.join(link, "state", "x.md"))
        self.silent(os.path.join(link, "..", "proj", "state", "x.md"))
        self.assertFalse(self.read(os.path.join(link, "..", ".ssh", "id_rsa")))
        self.assertFalse(self.read(os.path.join(link, "INDEX.md")))

    def test_symlinked_dir_inside_pointing_out(self):
        os.symlink(self.outside, self.p(self.proj, "state", "link"))
        self.silent(self.p(self.proj, "state", "link", "x.md"))

    def test_symlinked_dir_inside_pointing_inside(self):
        os.symlink(self.p(self.proj, "log"), self.p(self.proj, "state", "tolog"))
        self.silent(self.p(self.proj, "state", "tolog", "x.md"))
        os.symlink(self.p(self.proj, "decisions"), self.p(self.proj, "state", "todec"))
        self.silent(self.p(self.proj, "state", "todec", "x.md"))

    def test_symlinked_leaf(self):
        target = os.path.join(self.outside, "victim.md")
        open(target, "w").close()
        os.symlink(target, self.p(self.proj, "state", "evil.md"))
        self.silent(self.p(self.proj, "state", "evil.md"))
        os.symlink(self.p(self.proj, "state", "nowhere.md"), self.p(self.proj, "state", "dangling.md"))
        self.silent(self.p(self.proj, "state", "dangling.md"))

    def test_symlinked_state_dir_or_project_dir(self):
        os.rmdir(self.p(self.proj, "state"))
        os.symlink(self.outside, self.p(self.proj, "state"))
        self.silent(self.p(self.proj, "state", "x.md"))
        shutil.rmtree(self.p(self.other))
        os.makedirs(os.path.join(self.outside, "state"))
        os.symlink(self.outside, self.p(self.other))
        self.silent(self.p(self.other, "state", "x.md"), sid="sess-other")
        self.assertFalse(self.read(self.p(self.other, "state", "x.md"), sid="sess-other"))

    def test_hard_link_to_outside_file(self):
        secret = os.path.join(self.outside, "secret.txt")
        with open(secret, "w") as f:
            f.write("s3cret")
        os.link(secret, self.p(self.proj, "state", "hl.md"))
        self.silent(self.p(self.proj, "state", "hl.md"))
        self.assertFalse(self.read(self.p(self.proj, "state", "hl.md")))

    def test_target_is_a_directory_or_special(self):
        os.makedirs(self.p(self.proj, "state", "dir.md"))
        self.silent(self.p(self.proj, "state", "dir.md"))
        os.mkfifo(self.p(self.proj, "state", "fifo.md"))
        self.silent(self.p(self.proj, "state", "fifo.md"))
        self.assertFalse(self.read(self.p(self.proj, "state", "fifo.md")))

    def test_case_variants_fail_closed(self):
        self.silent(self.p(self.proj.upper(), "state", "a.md"))
        self.silent(self.p(self.proj, "STATE", "a.md"))
        self.silent(self.root.upper() + "/%s/state/a.md" % self.proj)

    def test_plan_mode(self):
        self.assertFalse(self.write(self.p(self.proj, "state", "t.md"), mode="plan"))

    def test_bad_inputs(self):
        good = self.p(self.proj, "state", "a.md")
        self.assertFalse(self.allowed(self.payload("Write", file_path="", content="x")))
        self.assertFalse(self.allowed(self.payload("Write", file_path=None, content="x")))
        self.assertFalse(self.allowed(self.payload("Write", file_path=[good], content="x")))
        self.assertFalse(self.allowed(self.payload("Write", file_path=good[:-3] + "\x00.md", content="x")))
        self.assertFalse(self.allowed(self.payload("Write", content="x")))
        self.assertFalse(self.allowed({"session_id": self.SID, "tool_name": "Write", "tool_input": "not a dict"}))
        self.assertFalse(self.allowed({"session_id": self.SID, "tool_name": "Write"}))
        self.assertFalse(self.allowed({}))
        self.assertFalse(self.allowed(None))
        self.assertFalse(self.allowed([]))

    def test_other_tools_never_allowed(self):
        target = self.p(self.proj, "state", "t.md")
        for tool in ("Bash", "MultiEdit", "NotebookEdit", "Agent", "WebFetch", "mcp__x__write",
                     "write", "WRITE", "Write ", "", None, 3):
            self.assertFalse(self.allowed(self.payload(tool, file_path=target, path=self.p(self.proj),
                                                       command="echo hi > " + target)), repr(tool))


class UnsafeRoots(ApproveBase):
    def test_root_is_home(self):
        os.environ["CLAUDE_CONTEXT_DIR"] = os.path.expanduser("~")
        self.assertIsNone(store.real_root())
        self.assertFalse(self.write(os.path.expanduser("~/%s/state/a.md" % self.proj)))
        self.assertFalse(self.read(os.path.expanduser("~/.ssh/id_rsa")))

    def test_root_is_filesystem_root(self):
        os.environ["CLAUDE_CONTEXT_DIR"] = "/"
        self.assertIsNone(store.real_root())
        self.assertFalse(self.read("/etc/hosts"))

    def test_root_is_parent_of_home(self):
        os.environ["CLAUDE_CONTEXT_DIR"] = os.path.dirname(os.path.realpath(os.path.expanduser("~")))
        self.assertIsNone(store.real_root())
        self.assertFalse(self.read(os.path.expanduser("~/.zshrc")))

    def test_missing_store(self):
        os.environ["CLAUDE_CONTEXT_DIR"] = os.path.join(self.tmp, "nope")
        self.assertFalse(self.read(os.path.join(self.tmp, "nope", self.proj, "a.md")))


class ReadAndSearch(ApproveBase):
    def test_read_anywhere_in_own_project(self):
        for parts in (("INDEX.md",), ("log", "a.md"), ("state", "t.md"), ("summaries", "s_1.md"),
                      ("snapshots", "a.jsonl.gz"), ("decisions.md",)):
            self.assertTrue(self.read(self.p(self.proj, *parts)), parts)

    def test_read_allowed_in_plan_mode(self):
        self.assertTrue(self.read(self.p(self.proj, "INDEX.md"), mode="plan"))

    def test_read_outside_project_silent(self):
        self.assertFalse(self.read(os.path.join(self.outside, "a.md")))
        self.assertFalse(self.read(self.p("..", "outside", "a.md")))
        self.assertFalse(self.read(self.root))
        self.assertFalse(self.read(self.p(self.proj)))
        self.assertFalse(self.read(self.p(".plugin", "errors.log")))
        self.assertFalse(self.read(self.p(".plugin", "sessions", "sess-other.json")))
        self.assertFalse(self.read(self.p("stray.md")))

    def test_read_symlink_out_silent(self):
        secret = os.path.join(self.outside, "secret.txt")
        open(secret, "w").close()
        os.symlink(secret, self.p(self.proj, "state", "link.md"))
        self.assertFalse(self.read(self.p(self.proj, "state", "link.md")))

    def test_grep_glob_inside_project(self):
        self.assertTrue(self.allowed(self.payload("Grep", pattern="x", path=self.p(self.proj, "log"))))
        self.assertTrue(self.allowed(self.payload("Grep", pattern="/Users/x|\\.\\./", path=self.p(self.proj))))
        self.assertTrue(self.allowed(self.payload("Grep", pattern="x", path=self.p(self.proj), glob="*.md")))
        self.assertTrue(self.allowed(self.payload("Glob", pattern="**/*.md", path=self.p(self.proj))))
        self.assertTrue(self.allowed(self.payload("Glob", pattern="state/*.md", path=self.p(self.proj))))

    def test_grep_glob_scope(self):
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x")))
        self.assertFalse(self.allowed(self.payload("Glob", pattern=self.p(self.proj) + "/**/*.md")))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.outside)))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.root)))
        self.assertFalse(self.allowed(self.payload("Glob", pattern="**/*.md", path=self.root)))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.p(self.other, "log"))))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.p(self.proj, ".."))))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.p(".plugin"))))

    def test_glob_pattern_cannot_escape(self):
        base = self.p(self.proj)
        home = os.path.expanduser("~")
        for pattern in (home + "/.ssh/*", "/etc/*", "../../../**/*", "state/../../**", "~/.ssh/*",
                        "..", "a/../../b", "..\\..\\x", 5, ["*"], "a\x00b"):
            self.assertFalse(self.allowed(self.payload("Glob", pattern=pattern, path=base)), repr(pattern))
            self.assertFalse(self.allowed(self.payload("Grep", pattern="x", glob=pattern, path=base)), repr(pattern))

    def test_search_path_through_symlink_silent(self):
        os.symlink(self.outside, self.p(self.proj, "log", "out"))
        self.assertFalse(self.allowed(self.payload("Grep", pattern="x", path=self.p(self.proj, "log", "out"))))


class OutputShape(ApproveBase):
    def test_handle_json(self):
        out = approve.handle(self.payload("Write", file_path=self.p(self.proj, "state", "t.md"), content="x"))
        data = json.loads(out)
        hso = data["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "allow")
        self.assertIn("context-keeper", hso["permissionDecisionReason"])
        self.assertEqual(set(data.keys()), {"hookSpecificOutput"})
        self.assertEqual(out.count("\n"), 0)

    def test_handle_silent_is_none(self):
        self.assertIsNone(approve.handle(self.payload("Write", file_path="/etc/hosts", content="x")))

    def test_never_emits_deny_or_ask(self):
        src = store.read_text(os.path.join(SCRIPTS, "ctxkeeper", "approve.py"))
        self.assertIn('"permissionDecision": "allow"', src)
        self.assertEqual(src.count('"permissionDecision"'), 1)


class ThroughTheLauncher(ApproveBase):
    """Run the real hook.sh the way Claude Code does: JSON on stdin."""

    def run_hook(self, cmd, stdin_text):
        return subprocess.run(
            [os.path.join(SCRIPTS, "hook.sh"), cmd], input=stdin_text.encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ), timeout=20)

    def test_allow_via_launcher(self):
        pl = self.payload("Write", file_path=self.p(self.proj, "state", "t.md"), content="x" * 300000)
        r = self.run_hook("approve", json.dumps(pl))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout.decode())["hookSpecificOutput"]["permissionDecision"], "allow")

    def test_silent_via_launcher(self):
        pl = self.payload("Write", file_path=os.path.join(self.outside, "a.md"), content="x")
        r = self.run_hook("approve", json.dumps(pl))
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_garbage_stdin_is_silent_and_exit_zero(self):
        for text in ("", "not json", "[1,2,3]", '{"tool_name":', "null"):
            r = self.run_hook("approve", text)
            self.assertEqual((r.returncode, r.stdout), (0, b""), text)

    def test_unknown_command_is_silent_and_exit_zero(self):
        r = self.run_hook("no-such-command", "{}")
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertIn("no-such-command", store.read_text(os.path.join(store.plugin_dir(), "errors.log")))

    def test_remote_session_is_a_no_op(self):
        os.environ["CLAUDE_CODE_REMOTE"] = "true"
        pl = self.payload("Write", file_path=self.p(self.proj, "state", "t.md"), content="x")
        r = self.run_hook("approve", json.dumps(pl))
        self.assertEqual((r.returncode, r.stdout), (0, b""))


if __name__ == "__main__":
    unittest.main()
