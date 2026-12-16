# Known limitations

**Applies to Round 2 source `2da368a` and the CPU launcher.** This package is for local evaluation. Review the [validation record](VALIDATION.md) for the evidence behind each claim.

## What to check before relying on a result

| Area | What can happen | What to do |
|---|---|---|
| Financial tables | A detached sign, a spanning header, a split table or a missing unit can put a figure in the wrong context. Loose tables and charts are especially difficult. The system can flag uncertainty, and an accepted value can still be wrong. | Check the amount, sign, row, column, period, scale and currency on the original page before using a material figure. Leave ambiguous values out of calculations. |
| Scanned pages | The CPU workflow can leave a page awaiting further OCR. A scanned blank reverse side can also be held. Other pages in a mixed document may still be searchable. | Check page-level coverage. A search miss cannot establish that the report omits a fact when pages remain unread. |
| Cross-references | The navigator can hold a note when numbering skips or its end is unclear. It can leave nested or ambiguous references unresolved. English ownership rules can miss unfamiliar wording or a different language. | Inspect the full path under **References**, including the owning document and page range. Check unresolved branches against the source. |
| Messages and files | Supported EML and Outlook MSG structures include common attachments. Unusual embedded objects, malformed containers, encrypted files and unsupported formats can be excluded or held. | Review each disposition. A clean parent message does not mean that all children were usable. |
| Storage and retrieval | Stage counts measure records. Equal counts can coexist with a wrong row label, a missing interpretation, an explicit exclusion or an unresolved reference. | Inspect mismatches, holds and drops independently. Check the source behind important facts. |
| Permission and conversation | The offline import leaves conversation analysis on hold. The opt-in command requires a verified case, explicit spend confirmation and Anthropic access. Unknown permissions can keep files locked. | Keep the restriction in place. A successful import does not grant permission to read a restricted attachment. |

Five pages of an earlier, separate OCR trial (8, 11, 12, 15 and 16) remained held after the remote reader failed its readiness check. That trial was not repeated for this release. The older SetA rehearsal recorded 992 layout flags among 5,395 entries across two annual reports. The flags include non-value material such as headings. They measure review workload and do not establish a financial error rate.

## Conversation analysis boundaries

- The local import scans and processes files before conversation analysis. A later decision to ignore a file controls its use as answer evidence. It does not prevent the earlier local processing. For mail that prohibits even local processing, do not use this workflow.
- The operator must allow any transmission to Anthropic. Sender roles depend on cited evidence. A summary is built from cited statements and can omit content. An ambiguous chronology can leave a change unresolved. Check the underlying message before acting.
- The launcher requires an intact, completed import, with no previous conversation result or spend. It cannot repair a partial import, replay a failed charge, replace a supervised review or produce implied answers automatically after a pending review. Inspect any partial result and reservations before considering follow-up work.
- Online models and rates can change. A rejected request, an unavailable model or insufficient budget may produce a partial analysis. The launcher does not activate paid follow-up chat or remote OCR.

## Operating boundaries

- **Archive limits.** ZIP expansion shares a limit of 256 entries and 128 MiB across the delivery, with at most five levels of expansion. Path, link, encryption and compression-ratio checks can exclude entries earlier. Outlook decoding also bounds message size and nesting.
- **Repeat imports.** Keep the original case path and its database. The launcher refuses an existing case folder. The same message in a different folder against the same database can also be refused. Reopen the original with `view`. For interrupted imports, preserve the original receipts for diagnosis.
- **Installation.** The installer targets Apple Silicon macOS and x86-64 Linux. Windows instructions use Ubuntu 24.04 under WSL 2. The Linux rehearsal used Docker. Windows on a physical machine and initial model downloads from an empty cache remain unverified. A changed download will fail the model checksum check.
- **PostgreSQL.** Use PostgreSQL 16 with its matching pgvector extension and a UTF-8 cluster. Native Mac database initialization reached the rehearsal host’s shared-memory limit. That rehearsal used a separate local Docker database. The launcher stops on a non-UTF-8 database. Bypassing it can produce a serialization error.
- **Historical scripts.** Use the documented CPU launcher, optional conversation command and test commands in the testing guide. Some historical scripts are retained for compatibility tests. The original single-report inputs, review labels and full development tree are excluded.
- **Local privacy.** The UI listens on the loopback address. Use a private checkout and keep the access code, originals, case folders, database and exports local. The procedure does not configure hosted or multi-tenant access.

## Validation boundary

The independent confirmation covered selected reference and ownership cases. It did not independently review the financial grid implementation or the dashboard changes. Regression tests and scripted browser checks do not establish performance on all unseen mail. The supervised end-to-end trial and live answer quality check remain outstanding. R4 conversation analysis is available as an opt-in step. Live accuracy on new threads, unfamiliar languages, ambiguous instructions and the ordinary-email review rate still need validation. Autonomous timeline memory (R7) remains deferred.

[Back to setup](README.md) · [Testing guide](TESTING.md)
