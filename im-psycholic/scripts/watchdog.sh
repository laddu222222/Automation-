#!/data/data/ai.antigem/files/usr/bin/bash
# Watchdog: restart the backend if it died (run via cron/manual loop).
# Usage: watchdog.sh [interval_seconds]   (default 120)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INTERVAL="${1:-120}"
echo "Watchdog active every ${INTERVAL}s (Ctrl+C to stop)"
while true; do
  if ! "$ROOT/scripts/start.sh" | grep -q "Already running"; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') backend was down - restarted"
  fi
  sleep "$INTERVAL"
done
