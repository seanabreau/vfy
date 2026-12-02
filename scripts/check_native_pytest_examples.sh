#!/usr/bin/env bash
set -euo pipefail

environment_python="${UV_PROJECT_ENVIRONMENT:-.venv}/bin/python"
temporary_environment=$(mktemp -d)
trap 'rm -rf "$temporary_environment"' EXIT

export UV_PROJECT_ENVIRONMENT="$temporary_environment/venv"
uv sync --locked --group pytest-examples --no-install-project --python "$environment_python"
uv pip install --python "$UV_PROJECT_ENVIRONMENT/bin/python" --no-deps "$1"
"$UV_PROJECT_ENVIRONMENT/bin/python" -m pytest -q \
  tests/integration/test_native_pytest_examples.py \
  tests/integration/test_pytest_native_rewrite_startup.py
