#!/usr/bin/env bash
# A4 Reader 1: PaddleOCR-VL 1.6 on every upright page. Uses the pinned environment that worked in the bake-off.
set -uo pipefail
cd "$(dirname "$0")"; RUN=${PIPELINE_RUN:-"$PWD/pipeline_run"}; V=${VENVS:-"$PWD/../.venvs"}
export PIPELINE_RUN="$RUN"
export PADDLE_VLLM_PORT=${PADDLE_VLLM_PORT:-8000}
seconds=${PADDLE_TIMEOUT_SECONDS:-7200}
server=${VLLM_BIN:-$V/vllm_0111/bin/vllm}
reader=${PADDLE_PY:-$V/paddle/bin/python}
[[ $PADDLE_VLLM_PORT =~ ^[1-9][0-9]{0,4}$ && $PADDLE_VLLM_PORT -le 65535 ]] || { echo "STOP: invalid local vLLM port"; exit 1; }
[[ $seconds =~ ^[1-9][0-9]{0,3}$ && $seconds -le 7200 ]] || { echo "STOP: invalid reader timeout (1–7200 seconds)"; exit 1; }
export HF_HOME=${HF_HOME:-$PWD/../.huggingface}
python3 -c "from common import require; require('a3_render')" || exit 1
CHK=$reader; [[ -x $CHK ]] || CHK=${TOOLS_PY:-python3}   # checking cached outputs needs no GPU or Paddle
TODO=$("$CHK" a4_run_paddle.py --count-todo 2>/dev/null || echo unknown)
if [[ "$TODO" == "0" ]]; then echo "Reader 1: every page already has a verified output (cache); checking only, no GPU server"; \
  "$CHK" -u a4_run_paddle.py 2>&1 | tee -a "$RUN/logs/reader1.log"; exit ${PIPESTATUS[0]}; fi
[[ -x $server && -x $reader ]] || { echo "STOP: pinned venvs not found under $V (vllm_0111, paddle). See RUNBOOK_A step 0."; exit 1; }
if curl -fsS --max-time 2 "http://127.0.0.1:$PADDLE_VLLM_PORT/v1/models" >/dev/null; then echo "STOP: something already serves port $PADDLE_VLLM_PORT"; exit 1; fi
VLLM=""; GPUMON=""
cleanup(){ [[ -n "$VLLM" ]] && kill $VLLM 2>/dev/null; [[ -n "$GPUMON" ]] && kill $GPUMON 2>/dev/null; wait 2>/dev/null; }
trap cleanup EXIT
nvidia-smi --query-gpu=timestamp,memory.used --format=csv -l 5 > "$RUN/logs/gpu_mem_reader1.csv" & GPUMON=$!
"$server" serve PaddlePaddle/PaddleOCR-VL-1.6 --trust-remote-code --host 127.0.0.1 --port "$PADDLE_VLLM_PORT" \
  --max-num-batched-tokens 16384 --no-enable-prefix-caching --mm-processor-cache-gb 0 \
  --gpu-memory-utilization 0.8 > "$RUN/logs/vllm_reader1.log" 2>&1 & VLLM=$!
ready=0
for i in $(seq 1 180); do
  kill -0 $VLLM 2>/dev/null || { echo "STOP: vLLM exited; see logs/vllm_reader1.log"; exit 1; }
  curl -fsS --max-time 3 "http://127.0.0.1:$PADDLE_VLLM_PORT/v1/models" > "$RUN/logs/reader1_served_models.json" && { ready=1; break; }; sleep 5
done
[[ "$ready" == 1 ]] || { echo "STOP: vLLM readiness timed out"; exit 1; }
# Keep the reader in the worker-owned process group. GNU timeout otherwise
# creates a separate group which survives the worker's interrupt cleanup.
timeout --foreground --kill-after=30s "${seconds}s" "$reader" -u a4_run_paddle.py 2>&1 | tee -a "$RUN/logs/reader1.log"
