#!/usr/bin/env python3
"""Reads the ClamAV log and admits ONLY files explicitly reported OK. Everything else goes to quarantine."""
import json, re, shutil, sys
from common import D, EXPECTED, sha256_file, write_receipt, require
log = (D["logs"] / "clamscan.log").read_text()
ver = (D["logs"] / "clamscan_version.txt").read_text().strip()
fresh = (D["logs"] / "freshclam.log").read_text()
m = re.search(r"clamscan_exit=(\d+)", log); code = int(m.group(1)) if m else -1
results = {}
for line in log.splitlines():
    mm = re.match(r"^(/.+?): (.+?)( FOUND| OK)$", line) or re.match(r"^(/.+?): (OK)$", line)
    if mm: results[mm.group(1)] = line.split(": ", 1)[1]
a1 = require("a1_intake")
files = [D["input"] / a1["input"]["file"]] + [D["staging"] / a["staged_as"] for a in a1["attachments"]]
expected_hashes = {a1["input"]["file"]: a1["input"]["sha256"], **{a["staged_as"]: a["sha256"] for a in a1["attachments"]}}
verdicts, admitted, held = [], [], []
for f in files:
    v = results.get(str(f))
    clean = (v == "OK" and sha256_file(f) == expected_hashes[f.name])
    verdicts.append({"file": f.name, "verdict": v or "NO RESULT (not scanned)", "clean": clean, "sha256": sha256_file(f)})
    if f.parent == D["staging"]:
        if clean and code == 0:
            dst = D["admitted"] / f.name; shutil.copy2(f, dst)
            if sha256_file(dst) != sha256_file(f): held.append(f.name); continue   # copy readback check
            admitted.append({"file": f.name, "sha256": sha256_file(dst)})
        else:
            shutil.move(str(f), D["quarantine"] / f.name); held.append(f.name)
eml_clean = verdicts[0]["clean"]
if code != 0 or held or not eml_clean or not admitted:
    reason = {1: "malware or limit alert FOUND", 2: "scanner error"}.get(code, f"clamscan exit {code}")
    write_receipt("a2_admission", "held", reason=reason, scanner=ver, scan_exit=code, signature_max_age_days=7, verdicts=verdicts, quarantined=held,
                  freshclam_ok="freshclam_exit=0" in fresh)
    sys.exit(1)
pdf = [a for a in admitted if a["file"].lower().endswith(".pdf")]
write_receipt("a2_admission", "ok", scanner=ver, scan_exit=code, signature_max_age_days=7, freshclam_ok="freshclam_exit=0" in fresh, verdicts=verdicts,
              admitted=admitted, pdf_matches_supplied_test_input=bool(pdf) and pdf[0]["sha256"] == EXPECTED["pdf_sha256"],
              summary=f"{len(admitted)} file(s) admitted, 0 quarantined")
