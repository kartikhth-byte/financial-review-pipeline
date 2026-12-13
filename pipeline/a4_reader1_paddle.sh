#!/usr/bin/env bash
# A4 Reader 1: PaddleOCR-VL 1.6 on every upright page. Uses the pinned environment that worked in the bake-off.
set -uo pipefail
cd "$(dirname "$0")"; RUN=${PIPELINE_RUN:-/workspace/pipeline_run}; V=${VENVS:-/workspace/bakeoff/venvs}
export HF_HOME=${HF_HOME:-/workspace/.huggingface}
python3 -c "from common import require; require('a3_render')" || exit 1
CHK=$V/paddle/bin/python; [[ -x $CHK ]] || CHK=${TOOLS_PY:-python3}   # checking cached outputs needs no GPU or Paddle
TODO=$($CHK a4_run_paddle.py --count-todo 2>/dev/null || echo unknown)
if [[ "$TODO" == "0" ]]; then echo "Reader 1: every page already has a verified output (cache); checking only, no GPU server"; \
  $CHK -u a4_run_paddle.py 2>&1 | tee -a $RUN/logs/reader1.log; exit ${PIPESTATUS[0]}; fi
[[ -x $V/vllm_0111/bin/vllm && -x $V/paddle/bin/python ]] || { echo "STOP: pinned venvs not found under $V (vllm_0111, paddle). See RUNBOOK_A step 0."; exit 1; }
if curl -fsS --max-time 2 localhost:8000/v1/models >/dev/null; then echo "STOP: something already serves port 8000"; exit 1; fi
VLLM=""; GPUMON=""
cleanup(){ [[ -n "$VLLM" ]] && kill $VLLM 2>/dev/null; [[ -n "$GPUMON" ]] && kill $GPUMON 2>/dev/null; wait 2>/dev/null; }
trap cleanup EXIT
nvidia-smi --query-gpu=timestamp,memory.used --format=csv -l 5 > $RUN/logs/gpu_mem_reader1.csv & GPUMON=$!
$V/vllm_0111/bin/vllm serve PaddlePaddle/PaddleOCR-VL-1.6 --trust-remote-code --port 8000 \
  --max-num-batched-tokens 16384 --no-enable-prefix-caching --mm-processor-cache-gb 0 \
  --gpu-memory-utilization 0.8 > $RUN/logs/vllm_reader1.log 2>&1 & VLLM=$!
ready=0
for i in $(seq 1 180); do
  kill -0 $VLLM 2>/dev/null || { echo "STOP: vLLM exited; see logs/vllm_reader1.log"; exit 1; }
  curl -fsS --max-time 3 localhost:8000/v1/models > $RUN/logs/reader1_served_models.json && { ready=1; break; }; sleep 5
done
[[ "$ready" == 1 ]] || { echo "STOP: vLLM readiness timed out"; exit 1; }
timeout --kill-after=30s 7200s $V/paddle/bin/python -u a4_run_paddle.py 2>&1 | tee -a $RUN/logs/reader1.log
