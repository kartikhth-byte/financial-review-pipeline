# Add-on: demo chat UI with follow-up questions

Install this **after** `run.sh` from RUNBOOK_FINAL has finished. Do not swap files while a run is in progress.

The add-on does not change the batch evaluation. `run.sh` still uses the same answer prompt and tools. Chat mode adds two things on top:

- **Follow-ups:** the last 4 turns are passed as context, so questions like "and the year before?" work.
- **A clarify outcome:** for genuinely ambiguous questions (Group, core Treasury or Trust Statement), the model can ask the user instead of guessing.

The ideas come from the Needle conversational search; no Needle code or LangGraph is used.

## Files (unzip over `pipeline_final/`; existing files with these names are replaced)

| File | What it is |
|---|---|
| `pipeline/ask.py` | Same batch behaviour; adds `answer(..., context=, chat=True)`, a chat-only prompt addition and the `clarify` field. |
| `pipeline/chat.py` | Conversation layer: turns table, context, replay by request id, and context dropped when the data changes. |
| `pipeline/fingerprint.py` | Same command-line use; now also importable. |
| `pipeline/ui_server.py` | The web app (standard library plus Pillow), protected by a token. |
| `pipeline/ui.html` | The web app's single page. |
| `ui.sh` | Starts the UI. |
| `tests/test_chat_offline.py` | Offline test with a scripted model; makes no API calls. |
| `package.sh` | Packages the results; now also includes the UI files. |

## Steps

**1. Offline test** (no cost, under a minute):
```
cd /workspace/final/pipeline_final/pipeline
PIPELINE_RUN=$(readlink -f ../runs/latest) ANSWER_BUDGET_USD=1 $VENVS/stagebc/bin/python ../tests/test_chat_offline.py
```
(Run `source env.sh` first so that `$VENVS` is set.) Expected: 8 checks true and `ALL PASS`.

**2. Start the UI:**
```
read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY
bash ui.sh
```
On your Mac, run `ssh -L 8765:localhost:8765 <the pod's SSH command>`. Then open the link that `ui.sh` printed, which contains `?token=...`, in your browser. If the pod exposes port 8765 through the RunPod HTTP proxy, you can use `bash ui.sh --public` with the proxy URL plus the same `?token=` instead. Never share the token.

**3. Live check** (about $0.50 in total; stay within `ANSWER_BUDGET_USD`, default $10 for this run's ledger). Ask these four questions in order in one conversation, and note the status of each:

1. "What was the Departmental Group's total operating income in 2024-25?" Expected: VERIFIED, page 143, (586) £m.
2. "And the year before?" Expected: VERIFIED, using 1 earlier turn, (645) £m.
3. "What were total assets?" Expected: CLARIFY, or an answer that states which entity and year it used. Either is acceptable; report which one happened.
4. Answer the clarifying question, e.g. "The Departmental Group, 31 March 2025." Expected: VERIFIED.

Click one source chip and confirm that the page image appears with the table outlined. Take a screenshot of the conversation.

**4. Stop the UI** with Ctrl-C, then run `bash package.sh` as in RUNBOOK_FINAL. The chat turns are in the database dump.

## Report back

Report the offline test result, the 4 statuses, the screenshot and the live spend. If anything fails, report it as it happened. Do not edit the code to make it pass.
