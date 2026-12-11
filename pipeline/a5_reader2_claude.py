#!/usr/bin/env python3
"""A5 Reader 2: Claude Sonnet 5.5 on every upright page. Resumable, budget-capped, never edits responses.
A page whose answer is cut off (max_tokens) is re-read as two overlapping halves, both kept and flagged."""
import base64, csv, io, json, os, re, sys, threading, time, uuid, fcntl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import anthropic
from PIL import Image
from common import D, require, write_receipt, sha256_file
from budget import Budget
render_receipt = require("a3_render")
MODEL = os.environ.get("READER2_MODEL", "claude-sonnet-5-5")
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.0, 20.0)}   # $/M tokens in, out
if MODEL not in PRICES: sys.exit(f"STOP: no price entry for {MODEL}")
PIN, POUT = PRICES[MODEL]
ONLY = {int(x) for x in os.environ.get("READER2_PAGES", "").split(",") if x.strip()}      # empty = all pages
STAGE = os.environ.get("READER2_STAGE", "a5_reader2")
BUDGET = float(os.environ.get("READER2_BUDGET_USD", "30")); WORKERS = int(os.environ.get("READER2_WORKERS", "6"))

PROMPT = (Path(__file__).parent / "reader2_prompt.txt").read_text()
OUT = D["raw"] / os.environ.get("READER2_OUT", "reader2_claude"); OUT.mkdir(parents=True, exist_ok=True)
client = anthropic.Anthropic(max_retries=0, timeout=180.0) if os.environ.get("ANTHROPIC_API_KEY") else None   # None: only cached pages can be used
ledger = Budget(D["logs"] / "reader2_budget.jsonl", BUDGET)
process_lock = open(D["logs"] / "reader2_process.lock", "a")
try: fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError: sys.exit("STOP: another Reader 2 process is running")
lock = threading.Lock(); spent = [0.0]
credits_exhausted = threading.Event()
PROMPT_HASH = __import__("hashlib").sha256(PROMPT.encode()).hexdigest()
logf = open(D["logs"] / f"{STAGE}_runs.csv", "a", newline=""); W = csv.writer(logf)

def img_block(im):
    buf = io.BytesIO(); im.save(buf, "PNG"); b = buf.getvalue(); mt = "image/png"
    if len(b) > 4_500_000: buf = io.BytesIO(); im.convert("RGB").save(buf, "JPEG", quality=95); b = buf.getvalue(); mt = "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(b).decode()}}

def parse(txt):
    s = txt.strip()
    m = re.match(r"^```(?:json)?\s*\n(.*)\n```\s*$", s, re.S)
    if m: s = m.group(1)
    return json.loads(s)

def call(stem, im, part):
    if credits_exhausted.is_set(): return "insufficient_credits", None
    t0 = time.time()
    attempt = uuid.uuid4().hex
    name = stem if part == "full" else f"{stem}_{part}"
    saved = OUT / "attempts" / name / attempt
    saved.mkdir(parents=True)
    try:
        messages = [{"role": "user", "content": [img_block(im), {"type": "text", "text": PROMPT}]}]
        counted = client.messages.count_tokens(model=MODEL, messages=messages).input_tokens
        if counted >= 90000: raise ValueError("input exceeds supported short-context pricing guard")
        upper_cost = ((counted * 1.1 + 32) * PIN + 24000 * POUT) / 1e6
        if not ledger.update(attempt, upper_cost, reserve=True): return "budget_stop", None
        r = client.messages.create(model=MODEL, max_tokens=24000, messages=messages)
    except Exception as e:
        (saved / "error.json").write_text(json.dumps({"type":type(e).__name__,"message":str(e)}))
        with lock:
            W.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), stem, part, "error", round(time.time()-t0, 1), "", "", "", f"{type(e).__name__}: {e}"]); logf.flush()
        if "credit balance is too low" in str(e).lower():
            credits_exhausted.set()
            return "insufficient_credits", None
        return "error", None
    txt = "".join(c.text for c in r.content if c.type == "text")
    cost = r.usage.input_tokens / 1e6 * PIN + r.usage.output_tokens / 1e6 * POUT
    ledger.update(attempt, cost)
    (saved / "response.json").write_text(r.model_dump_json())
    (saved / "raw.txt").write_text(txt)
    with lock: spent[0] += cost
    name = stem if part == "full" else f"{stem}_{part}"
    (OUT / f"{name}.raw.txt").write_text(txt)
    (OUT / f"{name}.meta.json").write_text(json.dumps({"model": r.model, "stop_reason": r.stop_reason, "usage": r.usage.model_dump(),
                                                        "part": part, "image_px": list(im.size), "prompt_sha256": PROMPT_HASH, "attempt_id": attempt, "cost_usd": cost}, indent=1))
    st = "ok"
    if r.stop_reason == "max_tokens": st = "truncated"
    else:
        try: (OUT / f"{name}.json").write_text(json.dumps(parse(txt), ensure_ascii=False))
        except Exception as e: st = "parse_fail"
    (saved / "status.json").write_text(json.dumps({"status":st,"cost_usd":cost}))
    with lock:
        W.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), stem, part, st, round(time.time()-t0, 1), r.usage.input_tokens, r.usage.output_tokens, cost, ""]); logf.flush()
    return st, txt

def complete(name):
    try:
        data = json.loads((OUT / f"{name}.json").read_text())
        meta = json.loads((OUT / f"{name}.meta.json").read_text())
        return isinstance(data, dict) and meta.get("stop_reason") != "max_tokens" and meta.get("model") == MODEL and meta.get("prompt_sha256") == PROMPT_HASH
    except (OSError, ValueError): return False

def do_page(row):
    stem = f"p{int(row['page']):03d}"
    if sha256_file(D["pages"] / f"{stem}.png") != row["upright_sha256"]: return stem, "input_hash_mismatch"
    if complete(stem) or (complete(stem + "_top") and complete(stem + "_bottom")): return stem, "skipped_done"
    if credits_exhausted.is_set(): return stem, "insufficient_credits"
    im = Image.open(D["pages"] / f"{stem}.png")
    meta = OUT / f"{stem}.meta.json"
    previous = json.loads(meta.read_text()) if meta.exists() else {}
    if previous and (previous.get("model") != MODEL or previous.get("prompt_sha256") != PROMPT_HASH):
        return stem, "configuration_mismatch"
    if previous.get("stop_reason") == "max_tokens": st = "truncated"
    else: st, _ = call(stem, im, "full")  # Retry invalid JSON on explicit stage rerun; attempts remain preserved.
    if st == "error": st, _ = call(stem, im, "full")           # one retry for API errors only
    if st == "truncated":                                      # dense page: two overlapping halves
        h = im.height; top = im.crop((0, 0, im.width, int(h * 0.56))); bot = im.crop((0, int(h * 0.44), im.width, h))
        s1, _ = ("ok", None) if complete(stem + "_top") else call(stem, top, "top")
        s2, _ = ("ok", None) if complete(stem + "_bottom") else call(stem, bot, "bottom")
        st = "split_ok" if s1 == s2 == "ok" else f"split_{s1}_{s2}"
    print(stem, st, f"${spent[0]:.2f}", flush=True)
    return stem, st

rows = [r for r in csv.DictReader(open(D["manifest"] / "pages.csv")) if r["status"] == "ok" and (not ONLY or int(r["page"]) in ONLY)]
expected = ONLY or set(range(1, int(render_receipt["pdf_page_count"]) + 1))
if {int(r["page"]) for r in rows} != expected:
    write_receipt(STAGE, "failed", reason="page manifest does not cover all requested pages")
    sys.exit(1)
with ThreadPoolExecutor(max_workers=WORKERS) as ex: results = dict(ex.map(do_page, rows))
bad = {k: v for k, v in results.items() if v not in ("ok", "split_ok", "skipped_done")}
write_receipt(STAGE, "ok" if not bad else "failed", model=MODEL, pages_expected=len(rows),
              outcomes=dict(__import__("collections").Counter(results.values())), problem_pages=bad,
              spent_this_run_usd=round(spent[0], 6), budget_usd=BUDGET, budget_committed_usd=ledger.update(), prompt_sha256=PROMPT_HASH,
              reason=None if not bad else "some pages errored/failed to parse; re-run this stage (done pages are skipped)",
              summary=f"{len(rows) - len(bad)}/{len(rows)} pages read; ${spent[0]:.2f} this run")

sys.exit(1 if bad else 0)
