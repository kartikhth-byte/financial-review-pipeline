"""Print pending upload flags or record one operator-verified false positive."""

import argparse
import json
import sys
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from upload_jobs import digest, write_json
from reviewed_text import pixel_sha


def record(run, index, reason):
    run = Path(run).resolve()
    flags = json.loads((run / "receipts/b3_ink_coverage.json").read_text())["flagged_not_reviewed"]
    if index is None:
        for i, flag in enumerate(flags, 1):
            print(i, flag)
        return
    if not reason or not reason.strip() or not 1 <= index <= len(flags):
        raise ValueError("Select one pending flag and give a review reason")
    target = run / "receipts/upload_ink_reviews.json"
    reviews = json.loads(target.read_text())
    binding = json.loads((run / "receipts/upload_render_binding.json").read_text())
    flag = flags[index - 1]
    stem = f"p{int(flag['page']):03d}"
    raw = run / "raw/reader1_paddle" / (stem + ".json")
    png = run / "pages" / (stem + ".png")
    if binding["files"][str(png.relative_to(run))] != digest(png):
        raise ValueError("changed page image")
    entry = dict(
        flag,
        reason=reason.strip(),
        reviewed_at=datetime.now(timezone.utc).isoformat(),
        reviewed_reader1_sha256=digest(raw),
        reviewed_pixel_sha256=pixel_sha(png),
    )
    second = run / "raw/reader2_sonnet" / (stem + ".json")
    entry.update(exact_region=True, dependencies={str(second.relative_to(run)): digest(second)})
    reviews["regions"].append(entry)
    write_json(target, reviews)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "--false-positive",
        type=int,
        help="One-based flag number after examining the actual page and both reader outputs",
    )
    parser.add_argument("--reason")
    args = parser.parse_args()
    record(args.run, args.false_positive, args.reason)
