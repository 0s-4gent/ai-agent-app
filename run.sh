#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -r backend/requirements.txt
fi
if [ -f .env ]; then
  exec .venv/bin/uvicorn app.main:app --app-dir backend --env-file .env --host 0.0.0.0 --port "${PORT:-8000}"
else
  exec .venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port "${PORT:-8000}"
fi
