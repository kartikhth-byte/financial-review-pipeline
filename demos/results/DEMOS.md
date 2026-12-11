# Failure demos (negative controls)

**7/7 behaved as expected.** Also shown in the main run: database restart with fingerprint unchanged, and an unsupported question (X3) answered with an abstention.

| Demo | Expected | Observed | Result |
|---|---|---|---|
| malware | held at admission, file quarantined, nothing rendered or stored | stopped at a2_admission; admission held; quarantined: 001_Financial.pdf 002_invoice_scan.com | PASS |
| scan_limit | file over the scan limit is held, not skipped as clean | stopped at a2_admission; admission held | PASS |
| corrupt_pdf | stops before any reading or storage, with a failed receipt | stopped at a3_render; reason: PDF cannot be opened: Failed to load document (PDFium: Data format error). | PASS |
| missing_page | reconciliation refuses to run and names the page | exit 1; failed reader output missing for some pages {'raw/reader1_paddle': [100]} | PASS |
| db_write_failure | storage exits with an error (nothing reported as stored); after restart the store verifies complete | store exit 1 (OperationalError: connection is bad: connection to server on socket "/tmp/pgsock/.s.PGSQL.5432" ); verify after restart exit 0 | PASS |
| index_error | verify fails naming the chunk; re-running storage re-embeds exactly that one; verify passes | verify exit 1 (named table_row:178:c47666104a484af2); repair embedded 1; verify after exit 0 | PASS |
| repeated_delivery | second run completes; database identical (no duplicates) | run stopped at: none; database unchanged: True; new embeddings: 0 | PASS |
