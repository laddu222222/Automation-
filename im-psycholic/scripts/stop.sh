#!/data/data/ai.antigem/files/usr/bin/bash
# I'M PSYCHOLIC - graceful stop
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
PIDFILE="data/server.pid"
if [ -f "$PIDFILE" ]; then
  PID="$(cat "$PIDFILE")"
  if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    echo "Stopped (pid $PID)"
  else
    echo "Not running (stale pid file)"
  fi
  rm -f "$PIDFILE"
else
  echo "Not running"
fi
