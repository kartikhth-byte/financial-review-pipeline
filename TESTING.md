# Test the checked-out candidate

## Run the audit tests

Complete the [installation](README.md) first. Run as a normal user in a fresh Bash shell from the checkout root, without provider credentials. The tests require Node.js, Tesseract, ClamAV, PostgreSQL 16, pgvector, local socket access and room for temporary database clusters.

~~~bash
source app/local.env
export PG_TEST_BIN="$PG_BIN"
export PATH="$PG_BIN:$PATH"
"$PY" -B check_audit_tests.py --list
"$PY" -B check_audit_tests.py
~~~

The first command with `--list` should report **146 findings, 218 distinct test references, 218 test methods**. The second runs those tests using temporary data, offline model settings and zero paid budgets. A missing reference, skip, failed assertion or unexpected result prevents success. The 146 findings share some tests and some findings require several tests.

## Check the R4 browser workflow

The [R4 test record](evidence/r4-ui.txt) covers 225 workflow and regression tests and the separate 218-test audit selection. Some tests appear in both. Use the checkout root and the same credential-free shell as above.

~~~bash
(
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 LANGSMITH_TRACING=false
  export EMBED_BACKEND=hash ANSWER_BUDGET_USD=0 SLICE_BUDGET_USD=0 OCR_BUDGET_USD=0 RUN_BUDGET_USD=0
  export PYTHONPATH="$PWD/app/pipeline:$PWD/app/tests"
  "$PY" -B -m unittest -v test_mail_workspace test_conversation_cli test_conversation_graph \
    test_ui_evidence_dashboard test_ui_correctness test_evidence_scope test_slice_simulation \
    test_r3_navigation_followup test_r3_report_regressions test_round2_reference_regressions \
    test_integrated_rereview test_reference_ownership test_financial_grid
)
~~~

The HTTP test starts the actual inbox on loopback with disposable PostgreSQL storage. It uses synthetic email, a simulated scanner, local hash embeddings and simulated model responses. It covers both EML and Outlook MSG, approval boundaries and a follow-up. No live provider is required.

For the separate visual walkthrough, use an environment with Playwright for Node.js and Chromium already installed. Run `node test_inbox_browser.cjs` from the checkout root. Set `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` for an alternate local Chromium binary. To keep screenshots, set `VISUAL_DIR` to an existing directory outside the checkout. This check uses the shipped interface with intercepted API responses at 1,360 × 900, 820 × 900 and 390 × 844. It verifies the flow from sign-in through reopening a saved case. All displayed figures and names are synthetic.

## Run the focused checks

Use the same shell. This selection covers the financial grid, dashboard, ownership rules, navigation and integrated corrections. Some tests also occur in the audit selection. Do not add the counts together.

~~~bash
(
  cd app/tests
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 LANGSMITH_TRACING=false
  export EMBED_BACKEND=hash ANSWER_BUDGET_USD=0 SLICE_BUDGET_USD=0 OCR_BUDGET_USD=0 RUN_BUDGET_USD=0
  export PYTHONPATH="$PWD/../pipeline:$PWD"
  "$PY" -B -m unittest -v test_reference_ownership test_integrated_rereview test_ui_evidence_dashboard test_r3_navigation_followup test_r3_report_regressions test_round2_reference_regressions test_financial_grid
)
~~~

## Test the optional command-line launcher offline

From the repository root after setup, use a shell without credentials. The tests require the PostgreSQL and CPU tools listed above. They use disposable cases, a synthetic scanner and simulated model responses.

~~~bash
source app/local.env
export PG_TEST_BIN="$PG_BIN" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export PATH="$PG_BIN:$PATH"
export RUN_BUDGET_USD=0 SLICE_BUDGET_USD=0 ANSWER_BUDGET_USD=0 OCR_BUDGET_USD=0
export EMBED_BACKEND=hash LANGSMITH_TRACING=false
export PYTHONPATH="$PWD/app/tests:$PWD/app/pipeline"
"$PY" -B -m unittest -v test_conversation_cli test_conversation_graph
~~~

The [activation check](evidence/conversation-activation.txt) passed 35 of 35 tests. Twelve cover the new entry point. The other 23 are existing conversation regressions from the full suite. The earlier full source suite predates the separate opt-in launcher.

## Earlier source and delivery results

| Run | Passed | Skipped | What ran |
|---|---:|---:|---|
| [Full source suite](evidence/full-suite.txt) | 1,111 of 1,111 | 0 | All discovered tests on the reviewed source |
| [Delivery audit](evidence/clone-audit.txt) | 218 of 218 | 0 | Every distinct test listed for the 146 findings |
| [Delivery focused checks](evidence/clone-focused.txt) | 162 of 162 | 0 | The seven modules above |

These runs used Ubuntu 24.04 on x86-64 with PostgreSQL 16, temporary databases and zero paid API spend. The two delivery selections share 14 tests. Both are subsets of the full run. The clone ran before the results were attached. These counts apply to the earlier delivery based on `2da368a`. The new inbox changes the application and adds tests.

The original test logs remain local. The linked files list the executed test identifiers and the SHA-256 of each original log. The full runner checked that every discovered test produced a success result and that the source fingerprint stayed unchanged during execution.

## How to read the evidence

The development suite runs on the complete source tree. The standalone repository includes the application, the named audit and focused checks and their supporting files. Use the commands above to reproduce these selections. Running unfiltered discovery in the delivery folder cannot reproduce the full source run.

The [register](AUDIT.md) connects findings to named tests. Its [machine-readable record](evidence/audit.json) identifies the implementation commit. The source fingerprint covers development files. The [delivery manifest](MANIFEST.sha256) covers the separate tracked handover tree, excluding the manifest itself. Neither checksum certifies that a financial figure was interpreted correctly.

## Prior rehearsal material

The [case receipts](evidence/cases.json), [reference checks](evidence/navigation.json) and [scripted interface checks](evidence/interface.json) describe the earlier CPU rehearsal on `735163c`. The [validation record](VALIDATION.md) documents the scope of those examples, including scripted inputs. The [dependency locks](locks) include the separate platform environments and model checksums.
