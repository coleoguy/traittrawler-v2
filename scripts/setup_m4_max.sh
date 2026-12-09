#!/usr/bin/env bash
set -euo pipefail

# TraitTrawler 2.0 — One-Command Apple Silicon M4 Max Local Compute Setup
# Installs uv + TraitTrawler backend + mlx-lm and launches a local/LAN OpenAI-compatible server.

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MODEL_ID="${TT_MLX_MODEL:-mlx-community/Qwen2.5-32B-Instruct-4bit}"
MLX_HOST="${TT_MLX_HOST:-127.0.0.1}"   # Set TT_MLX_HOST=0.0.0.0 to share with another Mac on your LAN
MLX_PORT="${TT_MLX_PORT:-8080}"

echo "==> TraitTrawler 2.0 Apple Silicon M4 Max Setup"
echo "    Repo:  $REPO_DIR"
echo "    Model: $MODEL_ID"
echo "    Bind:  http://${MLX_HOST}:${MLX_PORT}/v1"

if ! command -v uv >/dev/null 2>&1; then
  echo "==> Installing uv package manager..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> Syncing TraitTrawler 2.0 backend environment..."
uv sync --project "$REPO_DIR/backend"

echo "==> Installing mlx-lm into dedicated local inference tool environment..."
uv tool install --upgrade mlx-lm || true

echo ""
echo "==> Launching local MLX OpenAI-compatible server on http://${MLX_HOST}:${MLX_PORT}/v1"
echo "    First run will download $MODEL_ID (~18 GB for 32B 4-bit)."
echo "    In TraitTrawler Tab 6 (Compute & Model Hub), set:"
echo "      Local / LAN Server URL = http://${MLX_HOST}:${MLX_PORT}/v1"
echo "      Local Model ID         = ${MODEL_ID}"
echo ""
exec "$HOME/.local/bin/mlx_lm.server" --model "$MODEL_ID" --host "$MLX_HOST" --port "$MLX_PORT"
