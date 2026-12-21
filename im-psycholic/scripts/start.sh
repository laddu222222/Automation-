#!/data/data/ai.antigem/files/usr/bin/bash
# I'M PSYCHOLIC - backend launcher (Android/AntiGem environment)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"

mkdir -p data/logs
PIDFILE="data/server.pid"

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Already running (pid $(cat "$PIDFILE"))"
  exit 0
fi

# ensure frontend is built
if [ ! -f "$ROOT/frontend/dist/index.html" ]; then
  echo "Frontend not built - building now..."
  "$ROOT/scripts/build_frontend.sh" || echo "WARN: frontend build failed (API will still run)"
fi

echo "Starting I'M PSYCHOLIC on http://127.0.0.1:8765"
setsid nohup python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 \
  >> data/logs/server.out 2>&1 < /dev/null &
echo $! > "$PIDFILE"
sleep 2
if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Started (pid $(cat "$PIDFILE"))"
  echo "Dashboard: http://127.0.0.1:8765"
else
  echo "FAILED to start - last log lines:"
  tail -20 data/logs/server.out
  exit 1
fi
