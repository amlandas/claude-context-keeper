"""Shared fixtures for test_index.py and test_recall.py.

Every test gets a fresh CLAUDE_CONTEXT_DIR and CLAUDE_PROJECT_DIR in a temp
folder, so nothing touches the real ~/claude-context. By default the
`ctxkeeper.capture` module is made unimportable so results do not depend on
whether capture.py exists yet; tests that want a stub install one.
"""
import os
import shutil
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "context-keeper", "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import ctxkeeper  # noqa: E402
from ctxkeeper import index, recall, store  # noqa: E402,F401

_MISSING = object()


class StoreTestCase(unittest.TestCase):
    session_id = "sess-aaaa-1111"

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ck-test-"))
        self.root = os.path.join(self.tmp, "store")
        self.project = os.path.join(self.tmp, "myproject")
        os.makedirs(self.project)
        self._saved_env = {k: os.environ.get(k) for k in ("CLAUDE_CONTEXT_DIR", "CLAUDE_PROJECT_DIR")}
        os.environ["CLAUDE_CONTEXT_DIR"] = self.root
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        self._saved_mod = sys.modules.get("ctxkeeper.capture", _MISSING)
        self._saved_attr = getattr(ctxkeeper, "capture", _MISSING)
        self.block_capture()

    def tearDown(self):
        if self._saved_mod is _MISSING:
            sys.modules.pop("ctxkeeper.capture", None)
        else:
            sys.modules["ctxkeeper.capture"] = self._saved_mod
        if self._saved_attr is _MISSING:
            if hasattr(ctxkeeper, "capture"):
                delattr(ctxkeeper, "capture")
        else:
            ctxkeeper.capture = self._saved_attr
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- capture module control ------------------------------------------

    def block_capture(self):
        """Make `from . import capture` raise ImportError."""
        if hasattr(ctxkeeper, "capture"):
            delattr(ctxkeeper, "capture")
        sys.modules["ctxkeeper.capture"] = None

    def install_capture(self, catch_up=None, sweep=None):
        """Install a stub capture module; returns it (it records calls)."""
        mod = types.ModuleType("ctxkeeper.capture")
        mod.calls = []

        def _catch_up(state, deadline=None):
            mod.calls.append(("catch_up", state.get("session_id"), deadline))
            if catch_up:
                catch_up(state)

        def _sweep(slug, exclude_session_id=None, budget_s=None):
            mod.calls.append(("sweep", slug, exclude_session_id, budget_s))
            if sweep:
                sweep(slug)

        mod.catch_up = _catch_up
        mod.sweep = _sweep
        sys.modules["ctxkeeper.capture"] = mod
        ctxkeeper.capture = mod
        return mod

    # -- store helpers ---------------------------------------------------

    def payload(self, **extra):
        p = {"session_id": self.session_id, "cwd": self.project,
             "transcript_path": os.path.join(self.tmp, "t.jsonl")}
        p.update(extra)
        return p

    def new_session(self, session_id=None, **fields):
        """Create and save a session state for the temp project."""
        st = store.get_session(self.payload(session_id=session_id or self.session_id))
        st.update(fields)
        store.save_session(st)
        return st

    @property
    def slug(self):
        return store.slug_for(os.path.realpath(self.project))

    @property
    def pdir(self):
        return store.ensure_project(self.slug)

    def write(self, rel, text, mtime=None):
        path = os.path.join(self.pdir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def read(self, rel):
        with open(os.path.join(self.pdir, rel), "r", encoding="utf-8") as f:
            return f.read()

    def state_file(self, slug_name, topic=None, status=None, updated=None, body="Body.",
                   **extra):
        lines = ["---"]
        if topic:
            lines.append("topic: " + topic)
        if status:
            lines.append("status: " + status)
        if updated:
            lines.append("updated: " + updated)
        for k, v in extra.items():
            lines.append("%s: %s" % (k, v))
        lines.append("---")
        return self.write("state/%s.md" % slug_name, "\n".join(lines) + "\n" + body + "\n")

    def decision_file(self, name, body="", **meta):
        lines = ["---"] + ["%s: %s" % (k, v) for k, v in meta.items()] + ["---"]
        return self.write("decisions/%s.md" % name, "\n".join(lines) + "\n" + body + "\n")
