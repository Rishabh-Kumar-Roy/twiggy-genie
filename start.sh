#!/usr/bin/env bash
# Twiggy Genie — one-command local run.
# Creates a virtualenv on first run, installs dependencies, starts the server.
set -e
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q -r requirements.txt
PORT="${PORT:-8000}"
echo ""
echo "  Twiggy Genie is running at http://127.0.0.1:${PORT}"
echo "  Demo login: demo@twiggygenie.app / demo1234  (or the Demo button)"
echo "  MCP endpoint: http://127.0.0.1:${PORT}/mcp"
echo ""
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
