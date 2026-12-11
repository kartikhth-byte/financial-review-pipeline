# Final-code run: pinned versions + one recorded answer run

Why: the answer checker changed after the frozen run, and the brief requires pinned dependencies. Two changes in `pipeline/ask.py`, answer stage only:

- a decrease printed in words ("fell by 0.9%") now matches a value of −0.9
- claims citing an UNRESOLVED cell are held, and claims citing a single-reader cell carry a visible note

Extraction, chunks and stored data are **not** touched. The frozen results stay as they are; this run is reported next to them as the final-code version.

**Rules:** don't change any code, key, case or stored data. Each question is asked exactly once. Report failures exactly as they happen. KT types the API key with `read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY`.

## 1. Pin versions (pod with the network volume; a CPU pod is enough)

```bash
cd /workspace/pipeline_final            # the kit, updated from pipeline_update.zip
bash freeze_envs.sh                     # writes locks/tools.txt, stagebc.txt, paddle.txt, vllm_0111.txt, system.txt
```

Send back the `locks/` folder, then stop the pod. Later setups install from `locks/stagebc.txt` and print "installed from pinned lock".

## 2. Final-code answers (Mac, same database as the demo)

`ANSWER_BUDGET_USD=8` is the cap KT approved for this step. Don't raise it.

```bash
cd ~/Tools/pipeline_execution/demo/pipeline_final      # updated from pipeline_update.zip
export PIPELINE_RUN=$PWD/runs/20261211T132534Z PG_EXTERNAL=1 PIPELINE_DSN="$MAC_DSN" ANSWER_BUDGET_USD=8
cd pipeline && source ./env.sh
$PY ask.py --file questions.json --out $PIPELINE_RUN/answers_final_code      # the 9 email questions + 3 extras, once
cd .. && bash test_cases.sh                                                   # the frozen 15-case suite, once
```

Send back:

- `answers_final_code/` (all files)
- the new `test_cases/<time>/` folder
- the spend lines from the output
- `shasum -a 256 pipeline/ask.py`

Expected: every email answer VERIFIED, and T06 VERIFIED. If anything is HELD, report it as it is. Don't re-ask.
