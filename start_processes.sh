#!/usr/bin/env bash
#
# start_processes.sh
# Launches each program in PROCESSES[] in the background, records its PID,
# and writes a PID file that stop/restart scripts can read later.
#
# Log files are named "<UTC-date>-<name>.log" and are automatically closed
# and reopened under a new dated filename at 00:00 UTC each day, without
# interrupting the running process. This works via a small per-process log
# rotator that reads the program's output through a FIFO and writes it to
# the current day's log file, re-checking the UTC date on every line.
#
# Usage: ./start_processes.sh [--pidfile FILE] [--logdir DIR]

set -uo pipefail

PROCESSES=(
  "pydmap_read_kod.py"
  "pydmap_read_ksr.py"
  "pydmap_read_mcm.py"
  "pydmap_read_sps.py"
  "SocketReader_North.py"
  "SocketReader_South.py"
)

PIDFILE="processes.pid"
LOGDIR="./logs"
PYTHON_BIN="python3"

# --- optional CLI overrides -------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pidfile) PIDFILE="$2"; shift 2 ;;
    --logdir)  LOGDIR="$2";  shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

mkdir -p "$LOGDIR"

# Start fresh — truncate/create the pidfile
: > "$PIDFILE"

echo "Launching ${#PROCESSES[@]} process(es)..."

for prog in "${PROCESSES[@]}"; do
  if [[ ! -f "$prog" ]]; then
    echo "  WARNING: '$prog' not found in $(pwd), skipping." >&2
    continue
  fi

  name="$(basename "$prog" .py)"
  fifo="${LOGDIR}/.${name}.fifo"
  rm -f "$fifo"
  mkfifo "$fifo"

  # Background log rotator: reads program output from the FIFO and writes
  # it to logs/<YYYYMMDD>-<name>.log (UTC), switching files the moment the
  # UTC date changes — effectively closing/reopening at 00:00 UTC. Exits
  # on its own once the program closes the FIFO (process ends).
  (
    current_date=""
    logfile=""
    while IFS= read -r line; do
      today="$(date -u +%Y%m%d)"
      if [[ "$today" != "$current_date" ]]; then
        current_date="$today"
        logfile="${LOGDIR}/${current_date}-${name}.log"
      fi
      printf '%s\n' "$line" >> "$logfile"
    done < "$fifo"
    rm -f "$fifo"
  ) &

  nohup "$PYTHON_BIN" -u "$prog" > "$fifo" 2>&1 &
  pid=$!

  # Record as "name pid" — one line per process
  echo "${name} ${pid}" >> "$PIDFILE"
  echo "  started ${prog} (PID ${pid}), logging to ${LOGDIR}/<UTC-date>-${name}.log"
done

echo "Done. PIDs written to ${PIDFILE}"
