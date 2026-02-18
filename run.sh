#!/usr/bin/env bash
# Run scanalyzer locally without Docker.
#
# Configuration is loaded from .env in this directory (same file used by
# docker run --env-file).  Edit .env to set your API keys, folder paths, etc.
#
# Usage:
#   ./run.sh [--reset]
#
# Requirements:
#   uv  (https://github.com/astral-sh/uv)
set -euo pipefail

# Always run from the project root so pydantic-settings finds .env
cd "$(dirname "$0")"

exec uv run python -m scanalyzer.main "$@"
