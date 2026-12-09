#!/usr/bin/env bash
set -euo pipefail

# Double-click in Finder on macOS to launch TraitTrawler 2.0 and open the GUI in your browser.
REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
PORT="${TT_PORT:-8420}"
URL="http://127.0.0.1:${PORT}"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is not installed. Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

if curl -sf "${URL}/api/compute/status" >/dev/null 2>&1; then
  echo "TraitTrawler 2.0 is already running at ${URL}. Opening browser..."
  open "${URL}"
  exit 0
fi

echo "Starting TraitTrawler 2.0 at ${URL}..."
(sleep 2 && open "${URL}") &
exec uv run --project "${REPO_DIR}/backend" traittrawler serve --host 127.0.0.1 --port "${PORT}"
