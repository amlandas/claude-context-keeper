"""PreToolUse handler: the one narrow exception to "ask before any write".

Returns an allow decision only for file operations inside THIS SESSION'S
project folder in the store, ROOT/<slug>/:
  - Write / Edit of a `.md` file under  state/  or  decisions/
  - Read of a file anywhere in the project folder
  - Grep / Glob whose `path` is the project folder or inside it

For everything else it prints nothing, so Claude Code's normal permission
flow (including the usual prompt) applies unchanged. It never returns "deny"
or "ask": this hook can only ever remove a prompt inside the store, never add
or change behaviour outside it.

The rule is fail closed. A path is approved only when every program would
read it the same way:
  - it is absolute as written (no relative paths, no `~`)
  - it has no `..`, `.`, empty or trailing-slash components
  - it is inside the project folder BOTH as written and after symlinks are
    resolved, and the two agree, so there is no symlink anywhere below the
    project folder
  - an existing target is a regular file with exactly one hard link
Other projects' folders, the raw log, snapshots, summaries, the generated
INDEX.md / decisions.md and the plugin's own bookkeeping are deliberately NOT
writable through this exception, and other projects are not readable.
"""
import json
import os
import stat

from . import store

WRITE_TOOLS = ("Write", "Edit")
READ_TOOLS = ("Read",)
SEARCH_TOOLS = ("Grep", "Glob")
WRITABLE_SUBDIRS = ("state", "decisions")


def _strict(path):
    """The path if it is unambiguous as written, else None."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    if not path.startswith(os.sep) or path.startswith(os.sep * 2):
        return None  # relative, `~`, or the POSIX `//` special case
    if os.path.normpath(path) != path:
        return None  # `..`, `.`, doubled or trailing slashes
    return path


def _rel_inside(path, base):
    """Path components of `path` below `base`, or None when not inside it.
    An empty list means the path is `base` itself."""
    base = base.rstrip(os.sep)
    if path == base:
        return []
    if path.startswith(base + os.sep):
        return path[len(base) + 1:].split(os.sep)
    return None


def _project_bases(payload):
    """(lexical bases, real base) of this session's project folder, or None.
    Lexical bases are the spellings a tool call may use: under the store path
    as configured and under its symlink-resolved form."""
    sid = payload.get("session_id")
    if not isinstance(sid, str) or not sid:
        return None
    slug = store.load_session(sid).get("slug")
    if not isinstance(slug, str) or not slug or slug.startswith(".") or slug != store.safe_name(slug, 200):
        return None
    real_root = store.real_root()
    if real_root is None:
        return None
    real_base = os.path.join(real_root, slug)
    # The project folder must be a real directory, not a symlink to elsewhere.
    if os.path.realpath(real_base) != real_base or not os.path.isdir(real_base):
        return None
    lexical = [real_base]
    configured = os.path.join(store.root(), slug)
    if configured != real_base:
        lexical.append(configured)
    return lexical, real_base


def _locate(path, bases):
    """Components of `path` below the project folder when it is strictly and
    unambiguously inside it; else None. Also returns the resolved path."""
    lexical, real_base = bases
    p = _strict(path)
    if p is None:
        return None
    rel = None
    for base in lexical:
        rel = _rel_inside(p, base)
        if rel is not None:
            break
    if rel is None:
        return None
    real = os.path.realpath(p)
    if _rel_inside(real, real_base) != rel:
        return None  # a symlink below the project folder changed the target
    if any(part == "" or part.startswith(".") for part in rel):
        return None
    return rel, real


def _plain_file_or_absent(real):
    try:
        st = os.lstat(real)
    except OSError:
        return True
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _safe_pattern(pattern):
    """A glob that cannot reach outside the directory it is applied to."""
    if pattern is None:
        return True
    if not isinstance(pattern, str) or "\x00" in pattern:
        return False
    if pattern.startswith(os.sep) or pattern.startswith("~"):
        return False
    return ".." not in pattern.replace("\\", "/").split("/")


def decide(payload):
    """Return a short reason string when the call should be auto-approved,
    else None."""
    if not isinstance(payload, dict):
        return None
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or tool not in WRITE_TOOLS + READ_TOOLS + SEARCH_TOOLS:
        return None
    bases = _project_bases(payload)
    if bases is None:
        return None

    if tool in WRITE_TOOLS:
        if payload.get("permission_mode") == "plan":
            return None  # plan mode is a read-only promise; do not override it
        found = _locate(tool_input.get("file_path"), bases)
        if not found:
            return None
        rel, real = found
        # rel = ["state" | "decisions", ..., "name.md"]
        if len(rel) < 2 or rel[0] not in WRITABLE_SUBDIRS or not rel[-1].endswith(".md"):
            return None
        if not _plain_file_or_absent(real):
            return None
        return "write inside this project's %s folder" % rel[0]

    if tool in READ_TOOLS:
        found = _locate(tool_input.get("file_path"), bases)
        if not found:
            return None
        rel, real = found
        if not rel or not _plain_file_or_absent(real):
            return None
        return "read inside this project's context folder"

    # Grep / Glob
    found = _locate(tool_input.get("path"), bases)
    if not found:
        return None
    rel, real = found
    if tool == "Glob" and not _safe_pattern(tool_input.get("pattern")):
        return None
    if tool == "Grep" and not _safe_pattern(tool_input.get("glob")):
        return None
    if os.path.isdir(real) or _plain_file_or_absent(real):
        return "search inside this project's context folder"
    return None


def handle(payload):
    reason = decide(payload)
    if not reason:
        return None
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "context-keeper: " + reason,
        }
    })
