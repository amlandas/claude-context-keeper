"""Capture: copy every turn of a session transcript into the append-only raw
log, snapshot the transcript before compaction, and save compaction
summaries. Called by hook scripts via main.py; standard library, Python 3.8+.

Crash and deadline safety. main.py may raise a `Deadline` exception at any
moment (SIGALRM). Every step that changes durable state (log append, uuid
append, offset/counter update, state save, snapshot rename, lock release)
runs with SIGALRM blocked (`_no_alarm`), so the alarm is delivered only
between steps and on-disk state is always consistent: the log is written
first, then the uuids, then the offset advances.

Extra session-state keys owned by this module (besides those in store.py):
    inherit_checked   bool, first conversation record has been examined
    inherited         bool, transcript began with history from another session
    dedup_until       int, while offset < this, skip already-captured uuids
    snapshot_source_bytes  int, transcript bytes in the current snapshot
"""
import calendar
import contextlib
import gzip
import os
import signal
import time

from . import store
from . import transcript as tx

CHUNK = 1024 * 1024
BATCH_RECORDS = 300
BATCH_BYTES = 512 * 1024
INHERIT_SECONDS = 60
MAX_OTHER_UUID_FILES = 20
MAX_FILES_TOUCHED = 30
FIRST_PROMPT_CHARS = 120

PRECOMPACT_INSTRUCTIONS = (
    "When you write the summary, end it with a section titled "
    "\"State delta for context-keeper\". In it list, per topic: the current "
    "position; each decision made in the part of the conversation being "
    "summarized, with what changed, why, and what it replaced; and open "
    "questions. Keep exact names, file paths, numbers, commands and error "
    "messages verbatim. If nothing was decided, write \"No decisions.\""
)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _is_deadline(exc):
    return type(exc).__name__ == "Deadline"


_DEFERRED = (signal.SIGALRM, signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


@contextlib.contextmanager
def _no_alarm():
    """Defer the deadline alarm and termination signals until the block
    finishes, so a durable step is never cut in half. Claude Code sends
    SIGTERM when it times out or aborts a hook, and a closing terminal sends
    SIGHUP; both are delivered right after the block. Nests safely."""
    previous = None
    try:
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, set(_DEFERRED))
    except (AttributeError, ValueError, OSError):
        pass
    try:
        yield
    finally:
        if previous is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _zeros():
    return {"records": 0, "entries": 0, "bytes": 0}


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _parse_ts(s):
    if not isinstance(s, str) or len(s) < 19:
        return None
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def _uuid_path(session_id):
    return os.path.join(store.plugin_dir(), "uuids", store.safe_name(session_id, 100) + ".txt")


def _load_uuids(session_id):
    return set(ln.strip() for ln in store.read_text(_uuid_path(session_id)).splitlines() if ln.strip())


def _other_uuids(state):
    out = set()
    n = 0
    for st in store.sessions_for(state.get("slug")):
        sid = st.get("session_id")
        if not sid or sid == state.get("session_id"):
            continue
        out |= _load_uuids(sid)
        n += 1
        if n >= MAX_OTHER_UUID_FILES:
            break
    return out


def _log_path(state):
    return os.path.join(store.project_dir(state["slug"]), state["log_file"])


def _base(state):
    name = os.path.basename(state.get("log_file") or "")
    if name.endswith(".md"):
        name = name[:-3]
    return name or store.safe_name(state.get("session_id"), 100)[:8]


def _header(state):
    return (
        "# Session %s\n"
        "Project: %s\n"
        "Started: %s  Surface: %s\n"
        "Transcript: %s\n"
        "Raw log written by context-keeper. Append-only; do not edit.\n"
    ) % (state.get("session_id", "-"), state.get("project_root", "-"),
         state.get("started_at", "-"), state.get("surface", "-"),
         state.get("transcript_path", "-"))


def _looks_inherited(rec, state):
    first = _parse_ts(rec.get("timestamp"))
    started = _parse_ts(state.get("started_at"))
    return first is not None and started is not None and started - first > INHERIT_SECONDS


# --------------------------------------------------------------------------
# catch_up
# --------------------------------------------------------------------------

class _Batch(object):
    def __init__(self, start):
        self.start_pos = start
        self.end_pos = start
        self.parts = []
        self.size = 0
        self.uuids = []
        self.records = 0
        self.entries = 0
        self.user_turns = 0
        self.assistant_turns = 0
        self.tool_calls = 0
        self.first_prompt = None
        self.files = []
        self.last_ts = None
        self.lines = 0

    def add(self, rec):
        r = tx.render(rec)
        if r is None:
            return
        ts = rec.get("timestamp")
        ts = "_".join(ts.split()) if isinstance(ts, str) and ts.strip() else store.now_iso()
        for kind, body in r.entries:
            text = tx.format_entry(ts, kind, body)
            self.parts.append(text)
            self.size += len(text)
            self.entries += 1
        self.records += 1
        uid = rec.get("uuid")
        if isinstance(uid, str) and uid and "\n" not in uid:
            self.uuids.append(uid)
        if r.prompt is not None:
            self.user_turns += 1
            if self.first_prompt is None:
                self.first_prompt = " ".join(r.prompt.split())[:FIRST_PROMPT_CHARS]
        if r.assistant_turn:
            self.assistant_turns += 1
        self.tool_calls += r.tool_calls
        self.files.extend(r.files)
        self.last_ts = ts

    def full(self):
        return self.lines >= BATCH_RECORDS or self.size >= BATCH_BYTES


def _flush(state, batch, log_path, pending, result):
    """Commit one batch: log, then uuids, then state. Alarm-safe."""
    text = "".join(batch.parts)
    with _no_alarm():
        if text:
            if not os.path.exists(log_path):
                text = _header(state) + text
            store.append_text(log_path, text)
        if batch.uuids:
            store.append_text(_uuid_path(state["session_id"]), "\n".join(batch.uuids) + "\n")
        state["user_turns"] = _int(state.get("user_turns")) + batch.user_turns
        state["assistant_turns"] = _int(state.get("assistant_turns")) + batch.assistant_turns
        state["tool_calls"] = _int(state.get("tool_calls")) + batch.tool_calls
        if batch.first_prompt and not state.get("first_prompt"):
            state["first_prompt"] = batch.first_prompt
        if batch.files:
            files = [f for f in (state.get("files_touched") or []) if isinstance(f, str)]
            for f in batch.files:
                if f in files:
                    files.remove(f)
                files.append(f)
            state["files_touched"] = files[-MAX_FILES_TOUCHED:]
        if batch.last_ts:
            state["last_ts"] = batch.last_ts
        state.update(pending)
        pending.clear()
        result["bytes"] += batch.end_pos - batch.start_pos
        state["offset"] = batch.end_pos
        if "dedup_until" in state and state["offset"] >= _int(state.get("dedup_until")):
            state.pop("dedup_until", None)
        result["records"] += batch.records
        result["entries"] += batch.entries
        # Persist the new offset with the batch. If the process is killed
        # after this point, the next run resumes here instead of re-appending
        # everything since the last save. Callers hold the session lock.
        store.save_session(state)


def catch_up(state, deadline=None):
    """Capture new complete lines of state["transcript_path"] starting at byte
    state["offset"]; append rendered entries to the session's log file
    (store.project_dir(state["slug"]) / state["log_file"]); update `state` in
    place: offset, user_turns, assistant_turns, tool_calls, first_prompt,
    last_ts, files_touched. `deadline` is an absolute time.time() value; stop
    early when it passes and leave the rest for the next call. Does NOT take
    locks: the caller must hold the session lock. Saves state after every
    batch it writes. Returns {"records": int, "entries": int,
    "bytes": int}. Missing transcript -> zeros."""
    result = _zeros()
    if deadline is not None and time.time() >= deadline:
        return result
    path = state.get("transcript_path")
    if not path:
        return result
    try:
        size = os.path.getsize(path)
        f = open(path, "rb")
    except OSError:
        return result

    sid = state["session_id"]
    log_path = _log_path(state)
    offset = _int(state.get("offset"))
    pending = {}
    if size < offset:
        # The transcript was rewritten: start over, skipping what we have.
        offset = 0
        pending["dedup_until"] = size
        dedup_until = size
    else:
        dedup_until = _int(state.get("dedup_until"))
    skip = None
    if offset < dedup_until:
        skip = _load_uuids(sid)
        if state.get("inherited"):
            skip |= _other_uuids(state)
    inherit_pending = not state.get("inherit_checked")

    batch = _Batch(offset)
    stop = False
    try:
        f.seek(offset)
        buf = b""
        pos = offset          # file position of buf[0]
        while not stop:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            buf = buf + chunk if buf else chunk
            start = 0
            while True:
                nl = buf.find(b"\n", start)
                if nl < 0:
                    break
                line = buf[start:nl]
                start = nl + 1
                rec = tx.parse_line(line)
                if rec is not None:
                    if inherit_pending and tx.is_conversation(rec):
                        inherit_pending = False
                        pending["inherit_checked"] = True
                        if _looks_inherited(rec, state):
                            pending["inherited"] = True
                            pending["dedup_until"] = max(size, dedup_until)
                            skip = (skip or set()) | _load_uuids(sid) | _other_uuids(state)
                    uid = rec.get("uuid")
                    if not (skip and isinstance(uid, str) and uid in skip):
                        batch.add(rec)
                batch.lines += 1
                batch.end_pos = pos + start
                if batch.full():
                    _flush(state, batch, log_path, pending, result)
                    batch = _Batch(batch.end_pos)
                if deadline is not None and time.time() >= deadline:
                    stop = True
                    break
            buf = buf[start:]
            pos += start
        if batch.lines:
            _flush(state, batch, log_path, pending, result)
    finally:
        f.close()
    return result


# --------------------------------------------------------------------------
# Locked session runs
# --------------------------------------------------------------------------

def _refresh(state):
    """Re-read the saved state inside the lock (another hook may have advanced
    it since get_session), keeping the payload-derived fields."""
    fresh = store.load_session(state["session_id"])
    if not fresh.get("slug"):
        return state
    for k in ("cwd", "transcript_path", "surface", "last_seen"):
        if k in state:
            fresh[k] = state[k]
    return fresh


def _session_run(payload, budget_s=None, lock_timeout=2.0, after=None):
    """get_session, lock, catch_up, optional after(state), save. Returns
    (state, held)."""
    started = time.time()
    state = store.get_session(payload)
    deadline = started + budget_s if budget_s else None
    cm = store.lock("session-" + state["session_id"], timeout=lock_timeout)
    held = cm.__enter__()
    try:
        if not held:
            return state, False
        state = _refresh(state)
        try:
            try:
                catch_up(state, deadline)
            except Exception as exc:  # noqa: BLE001
                if _is_deadline(exc):
                    raise
                store.log_error("capture.catch_up", repr(exc)[:300])
            if after is not None:
                after(state)
        finally:
            with _no_alarm():
                store.save_session(state)
        return state, True
    finally:
        with _no_alarm():
            cm.__exit__(None, None, None)


def capture_session(payload, budget_s=None):
    """store.get_session(payload); take store.lock("session-" + session_id);
    catch_up; store.save_session. If the lock cannot be taken, do nothing (the
    next hook catches up). Returns the state dict (possibly unsaved if lock
    failed)."""
    return _session_run(payload, budget_s)[0]


def sweep(slug, exclude_session_id=None, budget_s=1.0, max_sessions=3):
    """Catch up other sessions of this project whose transcript has grown past
    their saved offset (sessions that crashed or were killed before their last
    hook ran). Uses store.sessions_for(slug); same per-session lock; skips
    sessions whose transcript file no longer exists. Never raises (except
    main.py's Deadline, which must propagate)."""
    try:
        deadline = time.time() + (budget_s or 0)
        done = 0
        for st in store.sessions_for(slug):
            if done >= max_sessions or time.time() >= deadline:
                break
            sid = st.get("session_id")
            tp = st.get("transcript_path")
            if not sid or sid == exclude_session_id or not tp:
                continue
            try:
                size = os.path.getsize(tp)
            except OSError:
                continue
            if size <= _int(st.get("offset")):
                continue
            cm = store.lock("session-" + sid, timeout=0.1)
            held = cm.__enter__()
            try:
                if not held:
                    continue
                state = store.load_session(sid)
                if not state.get("slug"):
                    continue
                try:
                    catch_up(state, deadline)
                finally:
                    with _no_alarm():
                        store.save_session(state)
                done += 1
            finally:
                with _no_alarm():
                    cm.__exit__(None, None, None)
    except Exception as exc:  # noqa: BLE001
        if _is_deadline(exc):
            raise
        store.log_error("capture.sweep", repr(exc)[:300])


# --------------------------------------------------------------------------
# Snapshot and summary
# --------------------------------------------------------------------------

def _snapshot(state):
    """Gzip-copy the transcript to snapshots/<base>.jsonl.gz (see module
    docs). Records state["snapshot"] and state["snapshot_source_bytes"]."""
    src = state.get("transcript_path")
    if not src or not os.path.isfile(src):
        return
    pdir = store.project_dir(state["slug"])
    sdir = store.ensure_dir(os.path.join(pdir, "snapshots"))
    base = _base(state)
    size = os.path.getsize(src)
    rel = state.get("snapshot") or os.path.join("snapshots", base + ".jsonl.gz")
    if size < _int(state.get("snapshot_source_bytes")):
        # Transcript shrank (rewritten): keep the older, larger snapshot.
        n = 1
        while os.path.exists(os.path.join(sdir, "%s.%d.jsonl.gz" % (base, n))):
            n += 1
        rel = os.path.join("snapshots", "%s.%d.jsonl.gz" % (base, n))
    target = os.path.join(pdir, rel)
    tmp = os.path.join(sdir, ".%s.tmp.%d" % (os.path.basename(target), os.getpid()))
    copied = 0
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=3) as gz:
                with open(src, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK)
                        if not chunk:
                            break
                        gz.write(chunk)
                        copied += len(chunk)
            raw.flush()
            os.fsync(raw.fileno())
        with _no_alarm():
            os.replace(tmp, target)
            state["snapshot"] = rel
            state["snapshot_source_bytes"] = copied
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_summary(state, summary, trigger, n):
    """Save a compaction summary under a name that is not in use yet, so one
    summary can never overwrite another. Returns (relative path, number)."""
    pdir = store.project_dir(state["slug"])
    while True:
        rel = os.path.join("summaries", "%s_%d.md" % (_base(state), n))
        text = "# Compaction summary %d\nSession: %s\nTime: %s  Trigger: %s\n\n%s\n" % (
            n, state.get("session_id", "-"), store.now_iso(), trigger, summary.rstrip("\n"))
        target = os.path.join(pdir, rel)
        store.ensure_dir(os.path.dirname(target))
        try:
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            n += 1
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return rel, n


# --------------------------------------------------------------------------
# Hook handlers
# --------------------------------------------------------------------------

def handle_stop(payload):
    capture_session(payload, budget_s=6.0)
    return None


def handle_session_end(payload):
    _session_run(payload, budget_s=0.9, lock_timeout=0.25)
    return None


def handle_pre_compact(payload):
    def after(state):
        try:
            _snapshot(state)
        except Exception as exc:  # noqa: BLE001
            if _is_deadline(exc):
                raise
            store.log_error("capture.snapshot", repr(exc)[:300])

    try:
        _session_run(payload, budget_s=25.0, lock_timeout=5.0, after=after)
    except Exception as exc:  # noqa: BLE001
        if _is_deadline(exc):
            raise
        store.log_error("capture.pre_compact", repr(exc)[:300])
    return PRECOMPACT_INSTRUCTIONS


def handle_post_compact(payload):
    summary = payload.get("compact_summary")
    if not isinstance(summary, str) or not summary.strip():
        summary = None
    trigger = store.one_line(payload.get("trigger") or "-", 40)

    def after(state):
        n = _int(state.get("compactions")) + 1
        with _no_alarm():
            rel = None
            if summary:
                rel, n = _write_summary(state, summary, trigger, n)
            state["compactions"] = n
            if rel:
                state["summaries"] = list(state.get("summaries") or []) + [rel]
            state["pending_compact"] = True

    state, held = _session_run(payload, budget_s=6.0, lock_timeout=5.0, after=after)
    if not held:
        # Could not lock: keep the summary text anyway; state catches up later.
        if summary:
            try:
                _write_summary(state, summary, trigger, _int(state.get("compactions")) + 1)
            except Exception as exc:  # noqa: BLE001
                if _is_deadline(exc):
                    raise
                store.log_error("capture.post_compact", repr(exc)[:300])
        store.log_error("capture.post_compact", "session lock busy; state not updated")
    try:
        from . import index
        index.rebuild(state["slug"])
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        if _is_deadline(exc):
            raise
        store.log_error("capture.index_rebuild", repr(exc)[:300])
    return None
