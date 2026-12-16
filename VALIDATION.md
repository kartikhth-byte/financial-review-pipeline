# Offline validation record

## R4 browser workflow · 17 December 2026

This delivery adds a local inbox, EML and MSG import, cost review, attachment decisions and follow-up approval to the previous launcher release `ebbd497`. The [R4 test record](evidence/r4-ui.txt) lists the executed checks. All 225 selected workflow and regression tests and all 218 audit tests passed on Ubuntu with PostgreSQL 16. The selections overlap. The [test guide](TESTING.md) includes reproduction steps.

The local HTTP test used a real server and database with simulated scanning and model responses. The separate browser exercise used synthetic responses in Chromium at desktop, tablet and phone widths. It covered upload, cancellation, consent, file review, cited results and follow-ups. No paid API call or GPU job ran. Live model quality, actual billing and deployment on a physical Windows machine remain unverified. The full 1,111-test result below predates the inbox.

## Earlier evidence for 2da368a

The application source is `2da368a37743035915e105a998717decdb2fe003`. The delivery repository has its own history and manifest. Review the [test scope](TESTING.md) and [known limitations](KNOWN_LIMITATIONS.md) before interpreting the results.

### Offline regressions

All 1,111 discovered source tests passed. The delivery clone also passed all 218 audit checks and all 162 tests in the focused selection. The [test record](TESTING.md) explains overlap and links to the individual results. The installed tools, pipeline and Docling environments matched all six platform locks on Apple Silicon macOS and Ubuntu x86-64. All 14 cached model files matched their checksums. The practice generator created five messages with the expected attachment counts. No paid model calls, GPU provisioning or external deployment were part of these checks.

### Optional R4 entry point

The separate delivery launcher passed [35 offline checks](evidence/conversation-activation.txt) on Ubuntu with synthetic mail, a disposable PostgreSQL database and simulated models. The tests exercised local preflight, non-interactive refusal, cancellation, spending controls, simultaneous launch protection, changed inputs, stored conversation results and pending attachment review. They do not measure live model accuracy, live pricing or credential validity. The original application tree and offline launcher are unchanged.

### Independent reference checks

The follow-up review cleared the external-owner correction. Earlier targeted checks had confirmed the note-boundary, incomplete-section and Outlook inventory fixes. The owner check distinguishes another organisation’s accounts from references to the current report.

| Example set | Correctly resolved | Correctly excluded | Held | Wrong resolution |
|---|---:|---:|---:|---:|
| Earlier 49 reference examples | 23 | 14 | 12 | 0 |
| 16 fresh ownership examples | 7 | 8 | 1 | 0 |

The first set had no silent omissions or incomplete ranges marked complete. One of its 12 holds was avoidable because note numbering skipped. In the second set the last note lacked a clear end. The reviewer also reported that 46 earlier regression tests passed. These figures concern the stated examples only. The confirmation did not independently assess the financial grid, UI implementation or complete test suite.

### Dashboard and page previews

The earlier `2da368a` build retained the UI introduced in `4b8a354`. Earlier scripted browser checks used synthetic responses at widths of 390, 1,024 and 1,360 pixels. They covered stage filters, nested reference paths and links. Desktop checks also covered a stale preview, denied access and an invalid image. These checks did not use live model answers.

## Earlier CPU rehearsal · source `735163c`

The six cases, navigation traces, scripted answer controls and installation results below belong to the earlier parser rehearsal. They have not been rerun on `2da368a`. They remain here to show what was measured and how to interpret the redacted records.

### Ingestion, storage and indexing

| Case | Documents verified | PDF pages | Chunks expected / stored / indexed | Case checks | Unexplained mismatches |
|---|---:|---:|---:|---:|---:|
| SetA | 4 | 235 | 1,729 / 1,729 / 1,729 | 574 | 0 |
| HTML without files | 1 | 0 | 1 / 1 / 1 | 19 | 0 |
| Two reports | 3 | 67 | 205 / 205 / 205 | 211 | 0 |
| Ambiguous comma example | 2 | 1 | 6 / 6 / 6 | 50 | 0 |
| Whole euros | 2 | 1 | 6 / 6 / 6 | 50 | 0 |
| Nested ZIP | 3 | 0 | 4 / 4 / 4 | 49 | 0 |
| **Total** | **15** | **304** | **1,951 / 1,951 / 1,951** | **953** | **0** |

All six cases were rechecked against the isolated database. A ZIP inside another ZIP expanded to a workbook and a Word document. The same PDF used in two cases retained separate source identities. The cross-document and cross-case negative probes rejected the wrong source. Five examples were generated for the rehearsal. SetA was the supplied development message.

SetA includes 16 quoted messages plus the incoming message. One date lacked timezone information. Its three PDFs contain 18, 109 and 108 pages. The parser reported layout uncertainty for **992 of 5,395 table entries** across the two annual reports, including non-value material such as headings. These flags describe the review workload. They do not count incorrect financial figures. The storage and index checks establish conservation of the produced records. They cannot certify every row, unit, period or amount. There are no awaiting-OCR pages in these cases. Five pages of a different historical report still require the previously documented OCR fallback.

### References and answers

The documentary navigation checks used real stored data, BGE retrieval, LangGraph and LangChain tools with scripted model responses. Eight targets were checked twice, once from natural search and once with the origin supplied. All 16 traces returned to the question, with consistent page reads and no unexplained branch closure errors. Fourteen matched the earlier key exactly. For the other two, the key lists PDF 105 alone for Note 27. Inspection of the PDF showed that the restatement tables continue through 106 and 107, with credits on 108. Both runs selected 105–107. The key remains intact. The independent reviewer also judged this specific case correct.

The generated long report exercised all 62 pages from 3 to 64 and a nested reference to page 66. Additional references outside the targeted branches were sometimes explicitly unresolved, including external addresses and ambiguous headings. [The navigation record](evidence/navigation.json) preserves those counts and reasons.

All six original conversation receipts were held because the intake budget was disabled. No paid answer or conversation model ran. Two synthetic controls used a test file policy and scripted evidence selection, page readings and entailment. Actual application code handled retrieval, arithmetic, evidence checks, persistence, page links and export.

- The whole-euro control produced **VERIFIED** for EUR 18,320 plus EUR 4,660, with a separate computed total of EUR 22,980.
- The comma control produced **PARTIAL**. The printed facts were shown, and arithmetic was withheld because the number convention was ambiguous.
- Both controls had two citations. Both JSON records matched the saved final content, both traces parsed, and the exported PDFs contained the question and both input amounts. Live answer quality was not evaluated.
- Chromium displayed the two citations, source image and 35 step controls on the partial example. The ten loss simulations each displayed the missing IDs. Original case files were unchanged.
- The clean-clone UI reproduced 574, 19 and 211 checks on SetA, the no-file example and the two-report example. It refused all five unapproved PDF page requests. [Interface evidence](evidence/interface.json)

### Installation and recovery notes

Apple Silicon macOS 15.6.1 passed clean Python environment setup with Python 3.12.15 for tools and the pipeline, Python 3.13.5 for Docling, Tesseract 5.5.1 and ClamAV 1.5.5. All 58, 98 and 108 installed packages respectively passed dependency checks. The second installation also verified all 14 cached model files and processed a separate one-page synthetic report. Native PostgreSQL startup hit the host’s shared-memory limit. The Mac rehearsal used isolated local Docker PostgreSQL 16.15 with pgvector 0.8.7 through a private socket. Native Mac database initialization remains unverified.

Ubuntu 24.04 x86-64 in Docker passed a clean CPU dependency setup using Python 3.12.3 and PostgreSQL 16.16 with pgvector 0.6.0. Using the PyTorch index for unrelated packages initially prevented resolution of a pinned dependency. The installer now selects the CPU index only for PyTorch packages. The first offline replay could not locate the cached Torch wheel until the CPU index was explicitly selected.

In a minimal Linux locale, PostgreSQL initialized under SQL_ASCII. Both initial storage steps failed with an error serializing bytes into the mismatch report. The exception was recorded in the rehearsal log.

~~~text
TypeError: Object of type bytes is not JSON serializable
~~~

The launch script now selects UTF-8 before startup and verifies the database encoding. A separate UTF-8 cluster passed all 50 checks and stored and indexed all six chunks. The underlying error formatting on a non-UTF-8 database remains a limitation if the launcher is bypassed. No existing database was converted. Actual Windows WSL 2, model downloads from a completely empty cache, and live answers are unverified.

[Back to setup](README.md) · [Current test evidence](TESTING.md)
