#!/usr/bin/env python3
"""Stage B2: arithmetic checks on every reconciled table. For each row whose name starts with Total/Net
(a printed total), test whether a contiguous run of the rows directly above it sums exactly to it, per column.
Outcome per check: pass | fail | no_numeric. Cells that take part in a passing sum are 'arith_confirmed'."""
import argparse, json, re
from collections import defaultdict, Counter
from pathlib import Path
ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); a = ap.parse_args()
OUT = Path(a.out)
cells = [json.loads(l) for l in open(OUT / "canonical/cells.jsonl")]
def num(s):
    if s is None: return None
    t = str(s).strip().replace("£", "").replace(",", "").replace(" ", "")
    if t in ("–", "-", "—", ""): return 0
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()")
    if not re.fullmatch(r"\d+(\.\d+)?", t): return None
    v = float(t) if "." in t else int(t)
    return -v if neg else v
grid = defaultdict(dict); labels = defaultdict(dict); ids = defaultdict(dict)
for i, c in enumerate(cells):
    if not c["table"].startswith("p") or "_r1t" in c["table"]: continue
    v = c.get("value", c.get("r2"))
    grid[c["table"]][(c["row_index"], c["col_index"])] = num(v); labels[c["table"]][c["row_index"]] = c["row_label"]; ids[c["table"]][(c["row_index"], c["col_index"])] = i
TOTAL = re.compile(r"^(total|net|balance at|at 31 march|closing)", re.I)
checks, confirmed = [], set(); st = Counter()
for t, g in grid.items():
    rows = sorted(labels[t]); cols = sorted({c for (_, c) in g})
    for r in rows:
        if not TOTAL.match(labels[t][r] or ""): continue
        for c in cols:
            tot = g.get((r, c))
            if tot is None: continue
            above = [x for x in rows if x < r]
            ok = None; members = []
            val = lambda x: g.get((x, c), 0)          # a row with no cell in this column printed a dash: nil
            for k in range(len(above) - 1, -1, -1):   # 1) a contiguous run of rows directly above
                window = above[k:]
                vals = [val(x) for x in window]
                if any(v is None for v in vals) or (len(window) < 2 and TOTAL.match(labels[t][window[0]] or "")): continue
                if abs(sum(vals) - tot) < 1e-6 and any(v != 0 for v in vals):
                    ok = True; members = window; break
            if not ok:                                 # 2) the sum of the last 2-4 printed totals above
                prev_tot = [x for x in above if TOTAL.match(labels[t][x] or "")]
                for n in (2, 3, 4):
                    sel = prev_tot[-n:]
                    if len(sel) == n and all(val(x) is not None for x in sel) and abs(sum(val(x) for x in sel) - tot) < 1e-6:
                        ok = True; members = sel; break
            if not ok and above:                       # 3) carried forward: equals the printed total directly above (nil rows between)
                prev_tot = [x for x in above if TOTAL.match(labels[t][x] or "")]
                if prev_tot and val(prev_tot[-1]) == tot and tot != 0 and all(val(x) in (0, None) for x in above if x > prev_tot[-1]):
                    ok = True; members = [prev_tot[-1]]
            nonzero = any(g.get((x, c)) not in (None, 0) for x in above)
            strong = (labels[t][r] or "").lower().startswith("total")
            res = "pass" if ok else (("fail" if strong else "fail_weak_label") if nonzero and tot != 0 else "no_numeric")
            st[res] += 1
            checks.append({"table": t, "total_row": labels[t][r], "col": c, "total": tot, "result": res,
                           "summed_rows": [labels[t][x] for x in members]})
            if ok:
                for x in members + [r]:
                    if (x, c) in ids[t]: confirmed.add(ids[t][(x, c)])
for i, c in enumerate(cells): c["arith_confirmed"] = i in confirmed
with open(OUT / "canonical/cells.jsonl", "w") as f:
    for c in cells: f.write(json.dumps(c, ensure_ascii=False) + "\n")
with open(OUT / "reports/arithmetic_checks.jsonl", "w") as f:
    for x in checks: f.write(json.dumps(x, ensure_ascii=False) + "\n")
by = Counter((c["status"], c["arith_confirmed"]) for c in cells)
summary = {"checks": dict(st), "cells_arith_confirmed": len(confirmed), "by_status_and_arith": {f"{k[0]}|{'arith_ok' if k[1] else 'no_arith'}": v for k, v in sorted(by.items())}}
(OUT / "reports/arithmetic_summary.json").write_text(json.dumps(summary, indent=1)); print(json.dumps(summary, indent=1))
