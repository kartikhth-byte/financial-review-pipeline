#!/usr/bin/env python3
"""Receipt for the answer step: how many answers the checker verified. Usage: c3_receipt.py <run>"""
import glob, json, sys
run = sys.argv[1]; st = [json.load(open(f)).get("status") for f in glob.glob(run + "/answers/*.json")]
c = {x: st.count(x) for x in set(st)}
json.dump({"stage": "c3_answers", "status": "ok" if st and c.get("VERIFIED", 0) == len(st) else "held",
           "summary": f"{c.get('VERIFIED', 0)} of {len(st)} answers verified", "counts": c}, open(run + "/receipts/c3_answers.json", "w"), indent=1)
