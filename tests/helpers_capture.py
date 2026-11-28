"""Shared helpers for tests/test_capture.py: an isolated store and synthetic
transcript builders. Nothing here touches the real ~/claude-context."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid as uuidlib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "context-keeper", "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from ctxkeeper import store  # noqa: E402


def iso(offset_s=0.0):
    t = time.time() + offset_s
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def new_uuid():
    return str(uuidlib.uuid4())


def dump(rec):
    return json.dumps(rec, separators=(",", ":"))


def user(text, uid=None, ts=None, **extra):
    rec = {"type": "user", "uuid": uid or new_uuid(), "timestamp": ts or iso(),
           "isSidechain": False, "sessionId": "s",
           "message": {"role": "user", "content": text}}
    rec.update(extra)
    return rec


def assistant(blocks, uid=None, ts=None, **extra):
    if isinstance(blocks, str):
        blocks = [{"type": "text", "text": blocks}]
    rec = {"type": "assistant", "uuid": uid or new_uuid(), "timestamp": ts or iso(),
           "isSidechain": False, "sessionId": "s",
           "message": {"role": "assistant", "model": "claude-test", "content": blocks}}
    rec.update(extra)
    return rec


def tool_use(name, inp, tid=None, **extra):
    return assistant([{"type": "tool_use", "id": tid or "toolu_" + new_uuid()[:8],
                       "name": name, "input": inp}], **extra)


def tool_result(content, is_error=False, tid="toolu_x", **extra):
    return user([{"type": "tool_result", "tool_use_id": tid, "content": content,
                  "is_error": is_error}], **extra)


def bookkeeping(kind="file-history-snapshot", size=100):
    return {"type": kind, "blob": "x" * size, "nested": {"type": "user"}}


class StoreCase(unittest.TestCase):
    """Fresh CLAUDE_CONTEXT_DIR and CLAUDE_PROJECT_DIR per test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ck-capture-")
        self._env = {k: os.environ.get(k) for k in
                     ("CLAUDE_CONTEXT_DIR", "CLAUDE_PROJECT_DIR", "CLAUDE_CODE_ENTRYPOINT")}
        os.environ["CLAUDE_CONTEXT_DIR"] = os.path.join(self.tmp, "store")
        self.project = os.path.join(self.tmp, "project")
        os.makedirs(self.project)
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        os.environ["CLAUDE_CODE_ENTRYPOINT"] = "test"
        self.tdir = os.path.join(self.tmp, "transcripts")
        os.makedirs(self.tdir)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- transcripts -------------------------------------------------------
    def tpath(self, sid):
        return os.path.join(self.tdir, sid + ".jsonl")

    def write(self, sid, recs, mode="w", trailing_newline=True):
        """recs: dicts or raw str lines."""
        lines = [r if isinstance(r, str) else dump(r) for r in recs]
        text = "\n".join(lines) + ("\n" if trailing_newline and lines else "")
        with open(self.tpath(sid), mode, encoding="utf-8") as f:
            f.write(text)
        return self.tpath(sid)

    def append(self, sid, recs, trailing_newline=True):
        return self.write(sid, recs, mode="a", trailing_newline=trailing_newline)

    def raw(self, sid):
        with open(self.tpath(sid), "rb") as f:
            return f.read()

    def payload(self, sid):
        return {"session_id": sid, "transcript_path": self.tpath(sid), "cwd": self.project}

    # -- store -------------------------------------------------------------
    def state(self, sid):
        return store.load_session(sid)

    def log_text(self, sid):
        st = self.state(sid)
        return store.read_text(os.path.join(store.project_dir(st["slug"]), st["log_file"]))

    @staticmethod
    def headings(text):
        return [ln for ln in text.splitlines() if ln.startswith("### ")]
