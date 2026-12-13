# Additional ink reviews for the Mac setup

A fresh Mac installation using Tesseract 5.5.5 and Leptonica 1.87.0
reported fourteen possible unread regions: ten matched existing reviews and
four were new. The original Linux Tesseract version was not captured in
`locks/system.txt`, so a version difference is a suspected cause, not a
confirmed diagnosis.

On 2026-12-13, Codex visually inspected the four original page regions and
confirmed that the source images matched the recorded run's pixel hashes.
The following reviews are included in `pipeline/ink_reviewed.json`:

| Physical PDF page | Flagged OCR | Review |
|---|---|---|
| 20 | `Elon` | The region says “KPI: Current Budget Deficit (£bn)”; Reader 1 already extracted that label. |
| 163 | `pel` | Printed page number 162; Reader 1 already extracted it. |
| 173 | `fal` | Printed page number 172; Reader 1 already extracted it. |
| 238 | `poy` | The edge of a photographed book and background; `poy` is not readable source text. |

Each new review includes hashes of the exact page pixels and Reader 1 file
used for that review. B3 accepts it only when both hashes match and its
bounding box passes the existing overlap threshold. Different pixels,
changed readings, or another unreviewed region still require review and
stop the run. Existing reviews and historical run records are preserved.

New customers follow `QUICKSTART.md`; no separate patch or download is
needed. Existing checkouts can update with `git pull --ff-only` and repeat
the normal `start_demo.sh` command. This creates a fresh run using cached
readings where pixels match; it does not resume or rewrite the failed run.

Validation covers acceptance of the four reviewed regions against the
original images/readings, and rejection of changed images, changed
readings, and unrelated regions. It does not establish that the entire
first-time setup has passed on a clean Mac.
