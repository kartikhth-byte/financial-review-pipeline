#!/usr/bin/env bash
# A2 Admission: ClamAV-scan the .eml and every staged attachment. Only files confirmed clean are admitted.
set -uo pipefail
cd "$(dirname "$0")"; RUN=${PIPELINE_RUN:-/workspace/pipeline_run}; mkdir -p $RUN/logs
python3 -c "from common import require; require('a1_intake')" || exit 1
if ! command -v clamscan >/dev/null; then apt-get update -y >/dev/null && apt-get install -y clamav >/dev/null; fi
# Fresh signatures; a failed update is recorded, and an old/missing database blocks admission.
freshclam --stdout > $RUN/logs/freshclam.log 2>&1; echo "freshclam_exit=$?" >> $RUN/logs/freshclam.log
clamscan --version > $RUN/logs/clamscan_version.txt 2>&1
# CLAM_MAX_* exist only so the scan-limit demo can prove an over-limit file is held, not skipped.
# Explicit limits ABOVE our file sizes, and alert (FOUND) if any limit is hit, so nothing is silently skipped.
clamscan --stdout --max-filesize=${CLAM_MAX_FILESIZE:-400M} --max-scansize=${CLAM_MAX_SCANSIZE:-1000M} --max-recursion=30 --max-files=100000 \
  --fail-if-cvd-older-than=7 --alert-exceeds-max=yes --alert-encrypted=yes --scan-mail=yes --scan-pdf=yes \
  $RUN/input/*.eml $RUN/staging/* > $RUN/logs/clamscan.log 2>&1
echo "clamscan_exit=$?" >> $RUN/logs/clamscan.log
python3 a2_admit.py
