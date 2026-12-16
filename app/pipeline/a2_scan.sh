#!/usr/bin/env bash
# Shared admission stage. ClamAV and definitions use the existing app setup.
set -euo pipefail
cd "$(dirname "$0")"
exec "${TOOLS_PY:-python3}" a2_scan.py
