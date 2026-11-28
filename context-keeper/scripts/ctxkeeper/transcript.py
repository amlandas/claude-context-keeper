"""Parse Claude Code transcript (JSONL) records and render them as raw-log
entries. Pure functions only: no I/O, no state. Standard library, Python 3.8+.

A transcript line is one JSON object. Only three top-level types matter:
`user`, `assistant` and `system` (the last only for compaction boundaries).
Everything else (bookkeeping records, subagent traffic, malformed lines) is
ignored.
"""
import json
import re

# Cheap pre-filter: a line that contains none of these byte strings cannot be
# a record we care about, so it is skipped without json.loads. Bookkeeping
# lines can be hundreds of KB each.
MARKERS = (b'"type":"user"', b'"type":"assistant"', b'"type":"system"')

PROMPT_CAP = 200000   # safety cap for user prompts, assistant text, summaries
META_CAP = 1000       # isMeta user records
TOOL_CAP = 2000       # rendered tool input
RESULT_CAP = 1500     # tool results

FILE_TOOLS = ("Write", "Edit", "NotebookEdit", "MultiEdit")

_HEADING_RE = re.compile(r"(?m)^### ")


def parse_line(line):
    """bytes -> record dict for a user/assistant/system main-thread record,
    else None. Never raises on bad input."""
    if not any(m in line for m in MARKERS):
        return None
    try:
        rec = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(rec, dict):
        return None
    if rec.get("type") not in ("user", "assistant", "system"):
        return None
    if rec.get("isSidechain") is True:
        return None
    return rec


def compaction_kind(rec):
    """'boundary', 'summary' or None.

    NOT yet verified against a real compacted transcript; keep all compaction
    detection here so it can be adjusted in one place."""
    if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
        return "boundary"
    if rec.get("type") == "user" and rec.get("isCompactSummary") is True:
        return "summary"
    return None


def is_conversation(rec):
    """True for records that carry conversation content (used to find the
    first conversation record of a transcript)."""
    return rec.get("type") in ("user", "assistant") and isinstance(rec.get("timestamp"), str)


def cap(text, limit):
    if len(text) <= limit:
        return text
    return "%s ... [truncated %d chars]" % (text[:limit], len(text) - limit)


def escape_body(text):
    """Keep entry bodies from forging entry headings: a body line starting
    with '### ' becomes '\\### ' (still renders the same in markdown)."""
    return _HEADING_RE.sub("\\\\### ", text)


def format_entry(ts, kind, body):
    body = escape_body(body.rstrip("\n")) if body else ""
    return "\n### %s %s\n%s\n" % (ts, kind, body)


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                out.append(b)
            elif isinstance(b, str):
                out.append({"type": "text", "text": b})
    return out


def _plain_text(content):
    """Text of a content value (string or blocks); images as [image]."""
    parts = []
    for b in _blocks(content):
        bt = b.get("type")
        if bt == "text":
            t = b.get("text")
            if isinstance(t, str) and t:
                parts.append(t)
        elif bt == "image":
            parts.append("[image]")
        elif isinstance(bt, str):
            parts.append("[%s]" % bt)
    return "\n".join(parts)


def _one(value):
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return " ".join(s.split())


def render_tool_input(name, inp):
    """Human-readable tool input, capped at TOOL_CAP chars."""
    if not isinstance(inp, dict):
        text = json.dumps(inp, ensure_ascii=False)
    elif name == "Bash":
        text = str(inp.get("command", ""))
        if inp.get("description"):
            text += "\n" + _one(inp["description"])
    elif name == "Write":
        text = "%s\n%s" % (inp.get("file_path", ""), inp.get("content", ""))
    elif name == "Edit":
        text = "%s\nold_string:\n%s\nnew_string:\n%s" % (
            inp.get("file_path", ""), inp.get("old_string", ""), inp.get("new_string", ""))
        if inp.get("replace_all"):
            text += "\n(replace_all)"
    elif name in ("Read", "Grep", "Glob"):
        main = {"Read": "file_path", "Grep": "pattern", "Glob": "pattern"}[name]
        parts = [_one(inp.get(main, ""))]
        for k in sorted(inp):
            if k != main and inp[k] not in (None, "", False):
                parts.append("%s=%s" % (k, _one(inp[k])))
        text = " ".join(parts)
    else:
        try:
            text = json.dumps(inp, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = repr(inp)
    return cap(text, TOOL_CAP)


class Rendered(object):
    """What one record contributes: log entries and counter effects."""
    __slots__ = ("entries", "prompt", "assistant_turn", "tool_calls", "files")

    def __init__(self):
        self.entries = []          # list of (kind, body)
        self.prompt = None         # real human prompt text, if any
        self.assistant_turn = False
        self.tool_calls = 0
        self.files = []


def render(rec):
    """Render one record (as returned by parse_line). Returns Rendered, or
    None when the record contributes nothing (e.g. a non-boundary system
    record)."""
    out = Rendered()
    kind = compaction_kind(rec)
    msg = rec.get("message")
    if not isinstance(msg, dict):
        msg = {}
    content = msg.get("content")

    if kind == "boundary":
        out.entries.append(("compaction", "Conversation compacted here."))
        return out
    if kind == "summary":
        out.entries.append(("compaction", cap(_plain_text(content), PROMPT_CAP)))
        return out

    rtype = rec.get("type")
    if rtype == "user":
        texts, real, results = [], [], []
        for b in _blocks(content):
            bt = b.get("type")
            if bt == "text":
                t = b.get("text")
                if isinstance(t, str) and t.strip():
                    texts.append(t)
                    real.append(t)
            elif bt == "image":
                texts.append("[image]")
            elif bt == "tool_result":
                results.append(b)
            elif isinstance(bt, str):
                texts.append("[%s]" % bt)
        if texts:
            body = "\n".join(texts)
            if rec.get("isMeta") is True:
                out.entries.append(("user (meta)", cap(body, META_CAP)))
            else:
                out.entries.append(("user", cap(body, PROMPT_CAP)))
                if real:
                    out.prompt = "\n".join(real)
        for b in results:
            label = "result error" if b.get("is_error") is True else "result"
            body = _plain_text(b.get("content")) or "(no output)"
            out.entries.append((label, cap(body, RESULT_CAP)))
        return out

    if rtype == "assistant":
        api_error = rec.get("isApiErrorMessage") is True
        pending = []

        def flush_text():
            if pending:
                label = "assistant (api error)" if api_error else "assistant"
                out.entries.append((label, cap("\n\n".join(pending), PROMPT_CAP)))
                del pending[:]

        for b in _blocks(content):
            bt = b.get("type")
            if bt == "text":
                t = b.get("text")
                if isinstance(t, str) and t.strip():
                    pending.append(t)
                    if not api_error:
                        out.assistant_turn = True
            elif bt in ("tool_use", "server_tool_use"):
                flush_text()
                name = b.get("name") if isinstance(b.get("name"), str) else "?"
                inp = b.get("input")
                out.entries.append(("tool " + _one(name), render_tool_input(name, inp)))
                if bt == "tool_use":
                    out.tool_calls += 1
                if name in FILE_TOOLS and isinstance(inp, dict):
                    fp = inp.get("file_path") or inp.get("notebook_path")
                    if isinstance(fp, str) and fp:
                        out.files.append(fp)
            # thinking, redacted_thinking and anything unknown: skipped
        flush_text()
        return out

    return None
