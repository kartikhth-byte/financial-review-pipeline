#!/usr/bin/env bash
# Copy the recorded run's evidence into this repository. Never copies the supplied .eml or PDF.
# Usage: bash scripts/add_run_evidence.sh <path to runs/20261211T132534Z>
set -euo pipefail
SRC=$(cd "$1" && pwd); REPO=$(cd "$(dirname "$0")/.." && pwd); DST="$REPO/runs/$(basename "$SRC")"
rm -rf "$DST"; mkdir -p "$DST"
for d in manifest receipts raw stageB stageC answers answers_final_code answers_raw test_cases logs; do
  [[ -d "$SRC/$d" ]] && cp -R "$SRC/$d" "$DST/" || echo "note: $d not present"
done
for f in EVIDENCE.md evidence.json; do [[ -f "$SRC/$f" ]] && cp "$SRC/$f" "$DST/"; done
# Safety checks: refuse to continue if anything private or oversized got in.
bad=$(find "$DST" -type f \( -iname "*.eml" -o -iname "*.pdf" -o -iname "*.png" -o -iname "*.jpg" \) | head -5)
[[ -z "$bad" ]] || { echo "STOP: input or page-image files found:"; echo "$bad"; exit 1; }
big=$(find "$DST" -type f -size +95M | head -5)
[[ -z "$big" ]] || { echo "STOP: file over 95 MB (GitHub limit):"; echo "$big"; exit 1; }
if grep -rIl -e "sk-ant-" -e "hf_[A-Za-z0-9]\{30,\}" "$DST" >/dev/null; then echo "STOP: something that looks like an API key or token is in the run files"; exit 1; fi
echo "run evidence copied: $(find "$DST" -type f | wc -l | tr -d ' ') files, $(du -sh "$DST" | cut -f1)"
