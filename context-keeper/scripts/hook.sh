#!/bin/sh
# Launcher for every context-keeper hook.
# It must never break a session: it always exits 0, and prints nothing unless
# the Python handler does.
umask 077
DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)"
CMD="$1"
ROOT="${CLAUDE_CONTEXT_DIR:-$HOME/claude-context}"

note() {
  mkdir -p "$ROOT/.plugin" 2>/dev/null
  printf '%s [%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$CMD" "$1" >> "$ROOT/.plugin/errors.log" 2>/dev/null
}

# The hook's JSON arrives on stdin. Keep it, so a second interpreter can be
# tried if the first one turns out to be broken.
PAYLOAD="$(cat 2>/dev/null)"

for PY in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  RESOLVED="$(command -v "$PY" 2>/dev/null)" || continue
  [ -n "$RESOLVED" ] || continue
  # On a Mac without the Command Line Tools, /usr/bin/python3 is a stub that
  # opens an install dialog. That would put the user in the loop, so skip it.
  if [ "$RESOLVED" = "/usr/bin/python3" ] && [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then
    /usr/bin/xcode-select -p >/dev/null 2>&1 || continue
  fi
  printf '%s' "$PAYLOAD" | "$RESOLVED" -I "$DIR/main.py" "$@"
  RC=$?
  # main.py exits 0 whenever it runs at all. A small non-zero code means the
  # interpreter itself could not run it (broken shim, too old): try the next.
  # 128 and above means it was killed by a signal (a timeout): stop.
  case "$RC" in
    0) exit 0 ;;
    1|2|3|126|127) note "$RESOLVED could not run the hook (exit $RC); trying another python3" ;;
    *) exit 0 ;;
  esac
done

note "no usable python3 found; context-keeper is inactive"
exit 0
