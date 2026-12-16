# Known limitations

**Applies to the local R4 UI candidate built on the reviewed Round 2 source.** This package is for local evaluation. Review the [validation record](VALIDATION.md) for the evidence behind each claim.

## What to check before relying on a result

| Area | What can happen | What to do |
|---|---|---|
| Financial tables | A detached sign, a spanning header, a split table or a missing unit can put a figure in the wrong context. Loose tables and charts are especially difficult. The system can flag uncertainty, and an accepted value can still be wrong. | Check the amount, sign, row, column, period, scale and currency on the original page before using a material figure. Leave ambiguous values out of calculations. |
| Scanned pages | The CPU workflow can leave a page awaiting further OCR. A scanned blank reverse side can also be held. Other pages in a mixed document may still be searchable. | Check page-level coverage. A search miss cannot establish that the report omits a fact when pages remain unread. |
| Cross-references | The navigator can hold a note when numbering skips or its end is unclear. It can leave nested or ambiguous references unresolved. English ownership rules can miss unfamiliar wording or a different language. | Inspect the full path under **References**, including the owning document and page range. Check unresolved branches against the source. |
| Messages and files | Supported EML and Outlook MSG structures include common attachments. Unusual embedded objects, malformed containers, encrypted files and unsupported formats can be excluded or held. | Review each disposition. A clean parent message does not mean that all children were usable. |
| Storage and retrieval | Stage counts measure records. Equal counts can coexist with a wrong row label, a missing interpretation, an explicit exclusion or an unresolved reference. | Inspect mismatches, holds and drops independently. Check the source behind important facts. |
| Permission and conversation | Local import leaves conversation analysis on hold. The separate cost dialog requires a verified case, explicit confirmation and Anthropic access. Unknown permissions can keep files locked. | Keep the restriction in place. A successful import does not grant permission to read a restricted attachment. |

Five pages of an earlier, separate OCR trial (8, 11, 12, 15 and 16) remained held after the remote reader failed its readiness check. That trial was not repeated for this release. The older SetA rehearsal recorded 992 layout flags among 5,395 entries across two annual reports. The flags include non-value material such as headings. They measure review workload and do not establish a financial error rate.

## Conversation analysis boundaries

- The local import scans and processes files before conversation analysis. A later decision to ignore a file controls its use as answer evidence. It does not prevent the earlier local processing. For mail that prohibits even local processing, do not use this workflow.
- The operator must allow any transmission to Anthropic. Sender roles depend on cited evidence. A summary is built from cited statements and can omit content. An ambiguous chronology can leave a change unresolved. Check the underlying message before acting.
- The browser requires an intact, completed import without an existing analysis or spend before the first approval. Cases analysed previously through the terminal lack a UI allowance and are read-only for paid follow-ups. It cannot repair a partial import, replay a failed charge, replace a supervised review or produce implied answers automatically after a pending review. Inspect any partial result and reservations before considering follow-up work.
- Online models and rates can change. A rejected request, an unavailable model or insufficient budget may produce a partial analysis. Every paid follow-up requires its own approval within the original UI allowance. Remote OCR is disabled. An outstanding reservation blocks further payment until resolved.

## Operating boundaries

- **Upload size and sessions.** The inbox accepts a single EML or MSG up to 50 MiB per upload. It retains job progress in memory. After a server restart, reopen a completed case. An interrupted import can require manual receipt review.
- **Browser connection.** Start the local workspace using `bash start-app.sh`. The approval endpoints require an authenticated loopback request. Do not forward the port or expose the server over a network. Access codes and provider keys are separate.
- **Cost estimate.** The rough first-pass estimate assumes three UTF-8 bytes per token, two passes over message bodies, prompt overhead and a fixed output allowance. Tool use, page images and implied answers can raise costs. The ledger uses bundled rates and reservations. Confirm your provider limit separately.

- **Archive limits.** ZIP expansion shares a limit of 256 entries and 128 MiB across the delivery, with at most five levels of expansion. Path, link, encryption and compression-ratio checks can exclude entries earlier. Outlook decoding also bounds message size and nesting.
- **Repeat imports.** Keep the original case path and its database. A repeat upload reopens the completed case. The legacy terminal reader refuses an existing case folder. The same message in a different folder against the same database can also be refused. Reopen the original with `view`. For interrupted imports, preserve the original receipts for diagnosis.
- **Installation.** The installer targets Apple Silicon macOS and x86-64 Linux. Windows instructions use Ubuntu 24.04 under WSL 2. The Linux rehearsal used Docker. Windows on a physical machine and initial model downloads from an empty cache remain unverified. A changed download will fail the model checksum check.
- **PostgreSQL.** Use PostgreSQL 16 with its matching pgvector extension and a UTF-8 cluster. Native Mac database initialization reached the rehearsal host’s shared-memory limit. That rehearsal used a separate local Docker database. The launcher stops on a non-UTF-8 database. Bypassing it can produce a serialization error.
- **Historical scripts.** Use the browser workspace and the test commands in the testing guide. Some historical scripts are retained for compatibility tests. The original single-report inputs, review labels and full development tree are excluded.
- **Local privacy.** The UI listens on the loopback address. Use a private checkout and keep the access code, originals, case folders, database and exports local. The procedure does not configure hosted or multi-tenant access.

## Validation boundary

The independent confirmation covered selected reference and ownership cases. It did not independently review the financial grid implementation or the dashboard changes. Regression tests and scripted browser checks do not establish performance on all unseen mail. The supervised end-to-end trial and live answer quality check remain outstanding. R4 is available through the local UI. Its browser regression used simulated responses. The physical Windows installation, production pricing and acceptance on hidden email remain unverified. Live accuracy on new threads, unfamiliar languages, ambiguous instructions and the ordinary-email review rate still need validation. Autonomous timeline memory (R7) remains deferred.

[Back to setup](README.md) · [Testing guide](TESTING.md)
