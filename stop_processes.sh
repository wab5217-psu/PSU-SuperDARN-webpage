#!/usr/bin/env bash
#
# stop_processes.sh
# Reads the PID file written by start_processes.sh and kills each listed
# process. With --restart, also relaunches start_processes.sh afterward.
#
# Usage: ./stop_processes.sh [--pidfile FILE] [--restart|-r] [--signal SIG]

set -uo pipefail

PIDFILE="processes.pid"
SIGNAL="TERM"
RESTART=0
START_SCRIPT="./start_processes.sh"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --pidfile) PIDFILE="$2"; shift 2 ;;
    --signal)  SIGNAL="$2";  shift 2 ;;
    --restart|-r) RESTART=1; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

if [[ ! -f "$PIDFILE" ]]; then
  echo "PID file '$PIDFILE' not found — nothing to stop." >&2
  exit 1
fi

echo "Stopping processes listed in ${PIDFILE} (signal: ${SIGNAL})..."

while read -r name pid; do
  [[ -z "${name:-}" || -z "${pid:-}" ]] && continue

  if kill -0 "$pid" 2>/dev/null; then
    kill -"$SIGNAL" "$pid" 2>/dev/null \
      && echo "  stopped ${name} (PID ${pid})" \
      || echo "  WARNING: failed to signal ${name} (PID ${pid})" >&2
  else
    echo "  ${name} (PID ${pid}) not running, skipping."
  fi
done < "$PIDFILE"

# Clear the pidfile now that processes have been signaled
: > "$PIDFILE"

if [[ "$RESTART" -eq 1 ]]; then
  echo "Restarting..."
  "$START_SCRIPT" --pidfile "$PIDFILE"
fi
