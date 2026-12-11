#!/usr/bin/env bash
# Record the exact package versions of every environment that produced the run, into locks/*.txt.
# Run once on the pod (network volume attached) after a successful run. Changes no environment.
set -euo pipefail
source "$(dirname "$0")/pipeline/env.sh"; L="$(dirname "$0")/locks"; mkdir -p "$L"
for env in tools stagebc paddle vllm_0111; do
  p=$VENVS/$env/bin/python
  if [[ -x $p ]]; then uv pip freeze --python "$p" > "$L/$env.txt"; echo "$env: $(wc -l < "$L/$env.txt") packages"; else echo "$env: not present"; fi
done
python3 - "$L/system.txt" <<'PY'
import sys, platform, subprocess
out = [f"python {platform.python_version()}", f"platform {platform.platform()}"]
for c in (["psql", "--version"], ["clamscan", "--version"], ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"]):
    try: out.append(subprocess.run(c, capture_output=True, text=True, timeout=20).stdout.strip())
    except Exception as e: out.append(f"{c[0]}: {type(e).__name__}")
open(sys.argv[1], "w").write("\n".join(out) + "\n"); print("\n".join(out))
PY
echo "locks written to $L; commit them with the kit"
