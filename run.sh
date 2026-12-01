#!/usr/bin/env bash
# Everyday launcher: starts Ollama if it is installed and not running, then
# starts the app and opens it in your browser. Press Ctrl+C (or use the Quit
# button in the app) to stop.
set -euo pipefail
cd "$(dirname "$0")"

PORT="${JHA_PORT:-8787}"
URL="http://127.0.0.1:$PORT"

if [ ! -x .venv/bin/python ]; then
  echo "The app is not installed yet. Run ./install.sh first."
  exit 1
fi

ollama_up() { curl -s -m 2 -o /dev/null http://localhost:11434/api/version; }

echo "==> Checking Ollama"
if ollama_up; then
  echo "Ollama is already running."
elif command -v ollama >/dev/null 2>&1; then
  echo "Starting Ollama in the background..."
  nohup ollama serve >/dev/null 2>&1 &
  for _ in 1 2 3 4 5 6 7 8 9 10; do ollama_up && break; sleep 0.5; done
  ollama_up && echo "Ollama is running." || echo "Ollama did not start; the app will tell you how to fix it."
elif [ -d "/Applications/Ollama.app" ]; then
  echo "Opening the Ollama app..."
  open -a Ollama || true
else
  echo "Ollama is not installed; the app will offer hosted options only."
fi

if curl -s -m 2 -o /dev/null "$URL/api/state"; then
  echo "==> The app is already running. Opening $URL"
  (open "$URL" 2>/dev/null || xdg-open "$URL" 2>/dev/null || true)
  exit 0
fi

echo "==> Starting Job Hunt Assistant at $URL"
(
  for _ in $(seq 1 120); do
    if curl -s -m 1 -o /dev/null "$URL/api/state"; then
      echo "==> Opening your browser"
      open "$URL" 2>/dev/null || xdg-open "$URL" 2>/dev/null || echo "Open $URL in your browser."
      exit 0
    fi
    sleep 0.5
  done
) &
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning
