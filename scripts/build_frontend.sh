#!/data/data/ai.antigem/files/usr/bin/bash
# Build the React dashboard to frontend/dist (served by FastAPI)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/frontend"
if [ ! -d node_modules ]; then
  pnpm install
fi
pnpm build
echo "Dashboard built: $ROOT/frontend/dist/index.html"
