#!/usr/bin/env bash
# Compare your run with the recorded one: reconciled cells, chunks, and page pixels must be identical.
# Usage: bash scripts/compare_runs.sh runs/<your run>   [recorded run, default runs/20261211T132534Z]
set -uo pipefail
NEW=${1:?usage: compare_runs.sh runs/<your run>}; OLD=${2:-runs/20261211T132534Z}; ok=1
h() { (cd "$1" && find "$2" -type f | sort | xargs cat | shasum -a 256 | cut -c1-16); }
for f in stageB/canonical stageC/chunks.jsonl; do
  a=$(h "$OLD" $f); b=$(h "$NEW" $f); [[ $a == "$b" ]] && echo "SAME       $f ($a)" || { echo "DIFFERENT  $f (recorded $a, yours $b)"; ok=0; }
done
python3 - "$OLD/manifest/pages.csv" "$NEW/manifest/pages.csv" <<'PY' || ok=0
import csv, sys
a, b = (list(csv.DictReader(open(p))) for p in sys.argv[1:3])
same = sum(x["upright_pixel_sha256"] == y["upright_pixel_sha256"] for x, y in zip(a, b))
print(f"{'SAME' if same == len(a) == len(b) else 'DIFFERENT':10s} page pixels ({same}/{len(a)} pages identical)"); sys.exit(0 if same == len(a) == len(b) else 1)
PY
[[ $ok == 1 ]] && echo "PASS: your run reproduces the recorded run" || { echo "FAIL: outputs differ"; exit 1; }
