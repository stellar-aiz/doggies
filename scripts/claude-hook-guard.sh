#!/usr/bin/env bash
set -u

case "${1:-}" in
  commit|push) action="$1" ;;
  *) echo 'Expected commit or push' >&2; exit 1 ;;
esac

# Claude's filter is best effort; complex unrelated commands can reach this guard.
# If input cannot be understood, run the check rather than silently skipping it.
# Claude allows the tool call through when a hook times out or exits nonzero
# (except exit 2); these checks are advisory, not a blocking security boundary.
python_cmd=python3
for candidate in python python3; do
  if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    python_cmd="$candidate"
    break
  fi
done
result=$("$python_cmd" -c '
import json, re, sys
try:
    command = json.load(sys.stdin)["tool_input"]["command"]
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    # Deliberately allow false positives, including git global options and quoted text.
    found = re.search(r"\bgit\b[\s\S]*\b" + sys.argv[1] + r"\b", command)
    print("run" if found else "skip")
except (ValueError, KeyError, TypeError):
    print("run")
' "$action") || result=run
if [ "$result" != skip ]; then
  exec "./scripts/pre-$action.sh"
fi
