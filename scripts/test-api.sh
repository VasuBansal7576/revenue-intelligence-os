#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

cdi_python="${CDI_PYTHON:-python3}"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=apps/api \
  "$cdi_python" -m pytest apps/api/tests
