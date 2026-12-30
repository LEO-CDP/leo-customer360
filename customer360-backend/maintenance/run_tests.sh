#!/bin/bash
# Runs the Maintenance Python test suite.
#
# Hermetic unit tests: no .env is loaded, so real alert or S3 settings never reach
# them. pytest.ini puts customer360-backend on the path (for `maintenance` and
# `email_engine`). The one real-PostgreSQL test starts a temporary container, so it
# needs Docker; set MAINTENANCE_TEST_DATABASE_URL to use another server instead.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="${SCRIPT_DIR}/.venv"
RECREATE_VENV=0
if [ ! -d "$VENV_DIR" ] || [ ! -x "$VENV_DIR/bin/python" ]; then
  RECREATE_VENV=1
else
  # A moved/copied venv can keep stale paths; recreate if sys.prefix no longer matches.
  VENV_PREFIX="$($VENV_DIR/bin/python -c 'import os, sys; print(os.path.realpath(sys.prefix))' 2>/dev/null || true)"
  if [ "$VENV_PREFIX" != "$VENV_DIR" ]; then
    echo "♻️  Detected stale virtual environment (prefix: ${VENV_PREFIX}). Recreating..."
    RECREATE_VENV=1
  fi
fi

if [ "$RECREATE_VENV" -eq 1 ]; then
  rm -rf "$VENV_DIR"
  echo "📦 Creating virtual environment at ${VENV_DIR}..."
  python3 -m venv "$VENV_DIR"
fi

VENV_PYTHON="$VENV_DIR/bin/python"

# No requirements.txt: maintenance ships in the Dagster image, which installs these
# for the other locations. Keep the Dagster pin in step with ../Dockerfile.
echo "📥 Installing requirements..."
"$VENV_PYTHON" -m pip install -q "dagster==1.13.26" "boto3>=1.34,<2" "psycopg2-binary>=2.9,<3" "pytest>=7.4,<9" "testcontainers[postgres]>=4.16,<5"

echo "🧪 Running Maintenance tests..."
"$VENV_PYTHON" -m pytest -v "$@"
# The Dagster cleanup script deletes rows too, but lives in ../scripts.
"$VENV_PYTHON" -m pytest -v ../scripts/test_dagster_db_maintenance.py
