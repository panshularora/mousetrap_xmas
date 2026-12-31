#!/bin/sh
# Runs inside the main Sprite: installs what the page and the agent need. No model tools: it never opens a model.
set -eu
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q fastapi==0.170.8 uvicorn==0.58.0 packaging==26.4
mkdir -p data
