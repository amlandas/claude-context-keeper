#!/bin/bash
# Hook probe wrapper. Records that the hook fired even if python3 is missing,
# then hands stdin to record.py. Always exits 0 so it can never break a session.
EVENT="$1"
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${PROBE_OUT:-$HERE/../../out}"
mkdir -p "$OUT" 2>/dev/null
printf '%s\t%s\tpython3=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$EVENT" "$(command -v python3 || echo MISSING)" >> "$OUT/fired.tsv" 2>/dev/null
PY="$(command -v python3 || echo /usr/bin/python3)"
PROBE_OUT="$OUT" "$PY" "$HERE/record.py" "$EVENT" 2>>"$OUT/errors.log"
exit 0
