#!/bin/bash
set -e
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"

# If already running, open browser immediately
if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
  open "http://127.0.0.1:8000" 2>/dev/null || xdg-open "http://127.0.0.1:8000"
  exit 0
fi

# Create .env from template on first run
if [ ! -f .env ] && [ -f .env.example ]; then
  echo "Creating .env from .env.example (edit it to change GCP project)..."
  cp .env.example .env
fi

# Optional: use a service-account key if one was placed in credentials/ (never committed)
if [ -f "$(pwd)/credentials/client_sa_key.json" ]; then
  export GOOGLE_APPLICATION_CREDENTIALS="$(pwd)/credentials/client_sa_key.json"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "[1/4] Installing runtime manager (first run only)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

if [ ! -x "backend/.venv/bin/uvicorn" ]; then
  echo "[2/4] Installing Python 3.12 and app requirements (first run takes 1-2 mins)..."
  uv venv --python 3.12 backend/.venv
  uv pip install --python backend/.venv/bin/python -r backend/requirements.txt
fi

if [ ! -f frontend/dist/index.html ]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "[ERROR] Node.js 20+ is required to build the UI. Install from https://nodejs.org and re-run."
    exit 1
  fi
  echo "[3/4] Building web UI (first run only)..."
  (cd frontend && npm install && npm run build)
fi

echo "[4/4] Starting Kisan-Setu... Browser will open automatically once ready."
(
  for i in $(seq 1 90); do
    if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
      (open "http://127.0.0.1:8000" 2>/dev/null || xdg-open "http://127.0.0.1:8000" 2>/dev/null) &
      break
    fi
    sleep 0.5
  done
) &

cd backend
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
