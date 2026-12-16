#!/usr/bin/env bash
# Negative controls: each demo breaks one thing on purpose and checks the pipeline STOPS (or repairs) loudly, never silently.
#   bash demos/run_demos.sh <supplied.eml>         (run after a successful bash scripts/run_round1_single_report.sh; uses runs/latest as the good run)
# Writes demos/results/DEMOS.md and results.json: expected vs observed for each demo. No API calls (--no-answers everywhere).
set -uo pipefail
# The historical restart/index controls require a dedicated disposable database.
# Product operators can use Case checks to simulate losses without changing data.
[[ ${DISPOSABLE_ROUND1_DEMO:-0} == 1 ]] || { echo 'Use Case checks or set DISPOSABLE_ROUND1_DEMO=1 on a disposable installation.'; exit 2; }
HERE=$(cd "$(dirname "$0")/.." && pwd); P=$HERE/pipeline; source $P/env.sh
EML=$(readlink -f "$1"); GOOD=$(readlink -f $HERE/runs/latest); R=$HERE/demos/results; mkdir -p $R; : > $R/results.jsonl
[[ -f $GOOD/receipts/c2_verify.json ]] && grep -q '"ok"' $GOOD/receipts/c2_verify.json || { echo "STOP: runs/latest is not a completed good run"; exit 1; }
trap 'ln -sfn $GOOD $HERE/runs/latest' EXIT   # whatever happens, runs/latest goes back to the good run
record() {  # record <demo> <expected> <observed> <pass true|false> <evidence path>
  python3 -c 'import json,sys;a=sys.argv[1:];print(json.dumps({"demo":a[0],"expected":a[1],"observed":" ".join(a[2].split()),"pass":a[3]=="true","evidence":a[4]}))' "$1" "$2" "$3" "$4" "$5" >> $R/results.jsonl
  echo ">> $1: $([[ $4 == true ]] && echo PASS || echo FAIL) — $3"
}
stopped_at() { python3 -c "import json,sys;s=[json.loads(l) for l in open(sys.argv[1])];f=[x['step'] for x in s if x['exit'] and not x.get('advisory')];print(f[0] if f else 'none')" $1/logs/steps.jsonl; }
rstat() { python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('status'))" $1 2>/dev/null || echo missing; }
newrun() { ls -td $HERE/runs/2* | head -1; }

echo "== 1. malware: email carries the EICAR test file"
python3 $HERE/demos/make_email.py $EML eicar $R/eicar.eml >/dev/null
bash "$HERE/scripts/run_round1_single_report.sh" $R/eicar.eml --no-answers > $R/eicar.log 2>&1; D=$(newrun); s=$(stopped_at $D)
q=$(ls $D/quarantine | tr '\n' ' '); [[ $s == a2_admission && $(rstat $D/receipts/a2_admission.json) == held && ! -e $D/pages/p001.png ]] && ok=true || ok=false
record malware "held at admission, file quarantined, nothing rendered or stored" "stopped at $s; admission $(rstat $D/receipts/a2_admission.json); quarantined: $q" $ok "$D"

echo "== 2. scan limit: scanner limit set below the PDF size (input size)"
LIMIT_BYTES=$(python3 -c 'import os,sys;print(max(1,os.stat(sys.argv[1]).st_size//2))' "$EML")
CLAM_MAX_FILESIZE="$LIMIT_BYTES" CLAM_MAX_SCANSIZE="$LIMIT_BYTES" bash "$HERE/scripts/run_round1_single_report.sh" $EML --no-answers > $R/scanlimit.log 2>&1; D=$(newrun); s=$(stopped_at $D)
[[ $s == a2_admission && $(rstat $D/receipts/a2_admission.json) == held ]] && ok=true || ok=false
record scan_limit "file over the scan limit is held, not skipped as clean" "stopped at $s; admission $(rstat $D/receipts/a2_admission.json)" $ok "$D"

echo "== 3. corrupted PDF: attachment truncated to half"
python3 $HERE/demos/make_email.py $EML corrupt_pdf "$R/corrupt.eml" >/dev/null || exit 1
bash "$HERE/scripts/run_round1_single_report.sh" $R/corrupt.eml --no-answers > $R/corrupt.log 2>&1; D=$(newrun); s=$(stopped_at $D)
[[ $s == a2_admission || $s == a3_render ]] && [[ ! -d $D/stageB ]] && ok=true || ok=false
record corrupt_pdf "stops before any reading or storage, with a failed receipt" "stopped at $s; reason: $(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('reason'))" $D/receipts/$s.json 2>/dev/null | head -c 150)" $ok "$D"

echo "== 4. missing page: one available page disappears before reconciliation"
D=$R/missing_page_run; rm -rf $D; mkdir -p $D; cp -r $GOOD/{manifest,receipts,raw} $D/; victim=$(find "$D/raw/reader1_paddle" -type f -name 'p[0-9]*.json' | sort | head -1)
[[ -f "$victim" ]] || { echo 'No reader page available for the negative control'; exit 1; }
page=$(basename "$victim" .json); page=$((10#${page#p}))
rm "$victim"
(cd $P && PIPELINE_RUN=$D $PY b1_reconcile.py --run $D --out $D/stageB > $R/missing_page.log 2>&1); rc=$?
reason=$(python3 -c "import json,sys;r=json.load(open(sys.argv[1]));print(r['status'],r.get('reason'),r.get('missing'))" $D/receipts/b1_reconcile.json)
[[ $rc -ne 0 && $reason == failed* && $reason == *"$page"* ]] && ok=true || ok=false
record missing_page "reconciliation refuses to run and names the page" "exit $rc; $reason" $ok "$D"

echo "== 5. failed database write: database is down when storage runs"
(cd $P && bash pg.sh stop >/dev/null)
(cd $P && $PY c2_store.py --run $GOOD --chunks $GOOD/stageC > $R/dbdown.log 2>&1); rc=$?
(cd $P && bash pg.sh start >/dev/null && $PY c2_verify.py --run $GOOD --chunks $GOOD/stageC > $R/dbdown_after.log 2>&1); rc2=$?
[[ $rc -ne 0 && $rc2 -eq 0 ]] && ok=true || ok=false
record db_write_failure "storage exits with an error (nothing reported as stored); after restart the store verifies complete" "store exit $rc ($(grep -m1 -oE 'OperationalError.{0,80}|STOP.{0,80}' $R/dbdown.log)); verify after restart exit $rc2" $ok "$R/dbdown.log"

echo "== 6. indexing error: one chunk loses its embedding"
CID=$(cd $P && $PY -c "import db;print(db.connect().execute(\"SELECT chunk_id FROM chunks ORDER BY chunk_id LIMIT 1 OFFSET (SELECT count(*) / 2 FROM chunks)\").fetchone()[0])")
(cd $P && $PY -c "import db;db.connect().execute(\"UPDATE chunks SET embedding=NULL WHERE chunk_id=%s\",(\"$CID\",))")
(cd $P && $PY c2_verify.py --run $GOOD --chunks $GOOD/stageC > $R/index_detect.log 2>&1); rc=$?
(cd $P && $PY c2_store.py --run $GOOD --chunks $GOOD/stageC > $R/index_repair.log 2>&1); rc2=$?
fixed=$(python3 -c "import json;print(json.load(open('$GOOD/stageC/store_receipt.json'))['embedded_this_run'])")
(cd $P && $PY c2_verify.py --run $GOOD --chunks $GOOD/stageC > $R/index_after.log 2>&1); rc3=$?
grep -q "$CID" $R/index_detect.log && [[ $rc -ne 0 && $rc2 -eq 0 && $fixed == 1 && $rc3 -eq 0 ]] && ok=true || ok=false
record index_error "verify fails naming the chunk; re-running storage re-embeds exactly that one; verify passes" "verify exit $rc (named $CID); repair embedded $fixed; verify after exit $rc3" $ok "$R/index_detect.log"

echo "== 7. repeated delivery: the same email arrives again"
(cd $P && $PY fingerprint.py $R/fp_before_redelivery.json >/dev/null)
bash "$HERE/scripts/run_round1_single_report.sh" $EML --cache $GOOD --no-answers > $R/redelivery.log 2>&1; D=$(newrun)
(cd $P && $PY fingerprint.py $R/fp_after_redelivery.json >/dev/null)
same=$(python3 -c "import json;print(json.load(open('$R/fp_before_redelivery.json'))==json.load(open('$R/fp_after_redelivery.json')))")
[[ $(stopped_at $D) == none && $same == True ]] && ok=true || ok=false
record repeated_delivery "second run completes; database identical (no duplicates)" "run stopped at: $(stopped_at $D); database unchanged: $same; new embeddings: $(python3 -c "import json;print(json.load(open('$D/receipts/c2_store.json'))['embedded_this_run'])")" $ok "$D"
ln -sfn $GOOD $HERE/runs/latest    # keep the original good run as 'latest'

python3 - $R <<'EOF'
import json, sys; R = sys.argv[1]; rows = [json.loads(l) for l in open(f"{R}/results.jsonl")]
L = ["# Failure demos (negative controls)", "", f"**{sum(r['pass'] for r in rows)}/{len(rows)} behaved as expected.** Also shown in the main run: database restart with fingerprint unchanged, and an unsupported question (X3) answered with an abstention.", "",
     "| Demo | Expected | Observed | Result |", "|---|---|---|---|"]
L += [f"| {r['demo']} | {r['expected']} | {r['observed']} | {'PASS' if r['pass'] else 'FAIL'} |" for r in rows]
open(f"{R}/DEMOS.md", "w").write("\n".join(L) + "\n"); json.dump(rows, open(f"{R}/results.json", "w"), indent=1); print("\n".join(L))
EOF
