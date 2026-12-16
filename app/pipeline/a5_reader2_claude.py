#!/usr/bin/env python3
"""A5 Reader 2: Claude Sonnet 5.5 on every upright page. Resumable, budget-capped, never edits responses.
A page whose answer is cut off (max_tokens) is re-read as two overlapping halves, both kept and flagged."""
import base64, csv, io, json, os, re, sys, threading, time, uuid, shutil, hashlib
from portable_lock import fcntl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import anthropic
from PIL import Image
from common import D, require, write_receipt, sha256_file, prepare_run

if __name__ == "__main__":
    prepare_run()
from budget import Budget
from reader_validation import valid_claude, claude_page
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
client = anthropic.Anthropic(max_retries=0, timeout=180.0) if BUDGET > 0 and os.environ.get("ANTHROPIC_API_KEY") else None
ledger = Budget(Path(os.environ['READER2_LEDGER']) if os.environ.get('READER2_LEDGER') else D["logs"] / "reader2_budget.jsonl", BUDGET)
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

def atomic_text(path, text):
    """Publish complete files only; attempts remain immutable recovery evidence."""
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('x') as stream:
            stream.write(text);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def usable(data,name):
    return claude_page(data,D['pages'].parent,int(name[1:])) if re.fullmatch(r'p\d+',name) else valid_claude(data)


def pixel_sha(path):
    with Image.open(path) as image:
        image=image.convert('RGB')
        return hashlib.sha256(f'{image.width}x{image.height}:'.encode()+image.tobytes()).hexdigest()


def input_matches(meta,path):
    if meta.get('input_sha256')==sha256_file(path):return True
    return bool(meta.get('input_pixel_sha256')) and meta['input_pixel_sha256']==pixel_sha(path)


def metadata(name):
    try:
        value=json.loads((OUT/f'{name}.meta.json').read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}


def archive_current(name):
    existing=[OUT/f'{name}{suffix}' for suffix in ('.json','.meta.json','.raw.txt')]
    existing=[path for path in existing if path.exists()]
    if not existing:return
    archive=OUT/'recovery'/name/uuid.uuid4().hex;archive.mkdir(parents=True)
    for path in existing:shutil.copy2(path,archive/path.name)


def publish(name,data,raw,meta):
    archive_current(name)
    atomic_text(OUT/f'{name}.raw.txt',raw)
    if data is not None:atomic_text(OUT/f'{name}.json',json.dumps(data,ensure_ascii=False))
    else:(OUT/f'{name}.json').unlink(missing_ok=True)
    # Metadata commits the pair. Its hash detects a crash between file writes.
    atomic_text(OUT/f'{name}.meta.json',json.dumps(meta,indent=1))


def response_record(saved,name):
    """Reconstruct publication from the first durable response, even if later
    raw/result/status writes were interrupted. The request binding predates API use."""
    request=json.loads((saved/'request.json').read_text())
    response=json.loads((saved/'response.json').read_text())
    if not isinstance(request,dict) or not isinstance(response,dict):raise ValueError('invalid attempt record')
    if request.get('attempt_id')!=saved.name or request.get('model')!=MODEL or request.get('prompt_sha256')!=PROMPT_HASH:raise ValueError('attempt identity differs')
    if response.get('model')!=MODEL:raise ValueError('response model differs')
    raw=''.join(block['text'] for block in response['content'] if block.get('type')=='text')
    usage=response['usage']
    if any(type(usage.get(key)) is not int or usage[key]<0 for key in ('input_tokens','output_tokens')):raise ValueError('invalid response usage')
    meta={**request,'model':response['model'],'stop_reason':response['stop_reason'],'usage':usage,
          'cost_usd':(usage['input_tokens']*PIN+usage['output_tokens']*POUT)/1e6}
    data=None
    if meta['stop_reason']!='max_tokens':
        try:data=parse(raw,name)
        except (ValueError,TypeError,KeyError):pass
    if data is not None:meta['data_sha256']=hashlib.sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()
    return {'meta':meta,'data':data,'raw':raw}


def recover(name):
    """Recover a durably saved response without another request or ledger reset."""
    if complete(name):return
    attempts=sorted((p for p in (OUT/'attempts'/name).glob('*') if p.is_dir()),key=lambda p:p.stat().st_mtime_ns,reverse=True)
    for saved in attempts:
        try:
            try:record=response_record(saved,name)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):record=json.loads((saved/'result.json').read_text())
            if not isinstance(record,dict):continue
            meta=record['meta'];data=record['data'];raw=record['raw']
            if not isinstance(meta,dict) or not isinstance(raw,str):continue
            page_name=name.split('_',1)[0]
            if meta.get('model')!=MODEL or meta.get('prompt_sha256')!=PROMPT_HASH:continue
            if not input_matches(meta,D['pages']/f'{page_name}.png'):continue
            if data is not None:
                if meta.get('stop_reason')=='max_tokens' or not usable(data,name):continue
                if hashlib.sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()!=meta.get('data_sha256'):continue
                if parse(raw,name)!=data:continue
            # A truncated/invalid response is also preserved for its explicit
            # continuation/retry policy; it is never declared a complete page.
        except (OSError,ValueError,KeyError,TypeError,AttributeError):continue
        if metadata(name)==meta:
            try:
                if (OUT/f'{name}.raw.txt').read_text()==raw and data is None and not (OUT/f'{name}.json').exists():return
            except OSError:pass
        publish(name,data,raw,meta)
        return


def parse(txt, name=None):
    s = txt.strip()
    m = re.match(r"^```(?:json)?\s*\n(.*)\n```\s*$", s, re.S)
    if m: s = m.group(1)
    data = json.loads(s)
    if not (usable(data,name) if name else valid_claude(data)): raise ValueError("empty or invalid reader page schema")
    return data

def call(stem, im, part):
    if credits_exhausted.is_set(): return "insufficient_credits", None
    t0 = time.time()
    attempt = uuid.uuid4().hex
    name = stem if part == "full" else f"{stem}_{part}"
    saved = OUT / "attempts" / name / attempt
    saved.mkdir(parents=True)
    try:
        page_path=D['pages']/f'{stem}.png'
        source_binding={'input_sha256':sha256_file(page_path),'input_pixel_sha256':pixel_sha(page_path)}
        request={**source_binding,'model':MODEL,'prompt_sha256':PROMPT_HASH,'part':part,'image_px':list(im.size),'attempt_id':attempt}
        atomic_text(saved/'request.json',json.dumps(request))
        messages = [{"role": "user", "content": [img_block(im), {"type": "text", "text": PROMPT}]}]
        counted = client.messages.count_tokens(model=MODEL, messages=messages).input_tokens
        if counted >= 90000: raise ValueError("input exceeds supported short-context pricing guard")
        upper_cost = ((counted * 1.1 + 32) * PIN + 24000 * POUT) / 1e6
        if not ledger.update(attempt, upper_cost, reserve=True): return "budget_stop", None
        r = client.messages.create(model=MODEL, max_tokens=24000, messages=messages)
    except Exception as e:
        atomic_text(saved / "error.json",json.dumps({"type":type(e).__name__,"message":str(e)}))
        with lock:
            W.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), stem, part, "error", round(time.time()-t0, 1), "", "", "", f"{type(e).__name__}: {e}"]); logf.flush()
        if "credit balance is too low" in str(e).lower():
            credits_exhausted.set()
            return "insufficient_credits", None
        return "error", None
    txt = "".join(c.text for c in r.content if c.type == "text")
    cost = r.usage.input_tokens / 1e6 * PIN + r.usage.output_tokens / 1e6 * POUT
    # Persist the raw response before releasing the upper-cost reservation. A
    # crash keeps the reservation conservative rather than refunding an unknown call.
    atomic_text(saved / 'response.json',r.model_dump_json())
    atomic_text(saved / 'raw.txt',txt)
    ledger.update(attempt,cost)
    with lock: spent[0] += cost
    meta={"model":r.model,"stop_reason":r.stop_reason,"usage":r.usage.model_dump(),
          "part":part,"image_px":list(im.size),"prompt_sha256":PROMPT_HASH,"attempt_id":attempt,"cost_usd":cost,
          **source_binding}
    data=None;st='truncated' if r.stop_reason=='max_tokens' else 'ok'
    if st=='ok':
        try:data=parse(txt,name)
        except (ValueError,TypeError,KeyError):st='parse_fail'
    if data is not None:meta['data_sha256']=hashlib.sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()
    atomic_text(saved/'result.json',json.dumps({'meta':meta,'data':data,'raw':txt},ensure_ascii=False))
    atomic_text(saved/'status.json',json.dumps({'status':st,'cost_usd':cost}))
    publish(name,data,txt,meta)
    with lock:
        W.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), stem, part, st, round(time.time()-t0, 1), r.usage.input_tokens, r.usage.output_tokens, cost, ""]); logf.flush()
    return st, txt

def complete(name):
    try:
        data = json.loads((OUT / f"{name}.json").read_text())
        meta = metadata(name)
        if meta.get('data_sha256') and hashlib.sha256((OUT/f'{name}.json').read_bytes()).hexdigest()!=meta['data_sha256']:return False
        if (meta.get('input_sha256') or meta.get('input_pixel_sha256')) and not input_matches(meta,D['pages']/f"{name.split('_',1)[0]}.png"):return False
        return usable(data,name) and meta.get("stop_reason") != "max_tokens" and meta.get("model") == MODEL and meta.get("prompt_sha256") == PROMPT_HASH
    except (OSError, ValueError, TypeError): return False

def do_page(row):
    stem = f"p{int(row['page']):03d}"
    if sha256_file(D["pages"] / f"{stem}.png") != row["upright_sha256"]: return stem, "input_hash_mismatch"
    for name in (stem,stem+"_top",stem+"_bottom"):recover(name)
    if complete(stem): return stem, "skipped_done"
    if complete(stem + "_top") and complete(stem + "_bottom"): return stem, "split_requires_review"
    if BUDGET <= 0: return stem, 'blocked_budget'
    if client is None: return stem, 'missing_credential'
    if credits_exhausted.is_set(): return stem, "insufficient_credits"
    with Image.open(D["pages"] / f"{stem}.png") as image: im = image.copy()
    meta = OUT / f"{stem}.meta.json"
    previous = metadata(stem)
    if previous and (previous.get("model") != MODEL or previous.get("prompt_sha256") != PROMPT_HASH):
        return stem, "configuration_mismatch"
    if previous.get("stop_reason") == "max_tokens": st = "truncated"
    else: st, _ = call(stem, im, "full")  # Retry invalid JSON on explicit stage rerun; attempts remain preserved.
    if st == "error": st, _ = call(stem, im, "full")           # one retry for API errors only
    if st == "truncated":                                      # dense page: two overlapping halves
        h = im.height; top = im.crop((0, 0, im.width, int(h * 0.56))); bot = im.crop((0, int(h * 0.44), im.width, h))
        s1, _ = ("ok", None) if complete(stem + "_top") else call(stem, top, "top")
        s2, _ = ("ok", None) if complete(stem + "_bottom") else call(stem, bot, "bottom")
        st = "split_requires_review" if s1 == s2 == "ok" else f"split_{s1}_{s2}"
    print(stem, st, f"${spent[0]:.2f}", flush=True)
    return stem, st

rows = [r for r in csv.DictReader(open(D["manifest"] / "pages.csv")) if r["status"] == "ok" and (not ONLY or int(r["page"]) in ONLY)]
expected = ONLY or set(range(1, int(render_receipt["pdf_page_count"]) + 1))
if {int(r["page"]) for r in rows} != expected:
    write_receipt(STAGE, "failed", reason="page manifest does not cover all requested pages")
    sys.exit(1)
with ThreadPoolExecutor(max_workers=WORKERS) as ex: results = dict(ex.map(do_page, rows))
bad = {k: v for k, v in results.items() if v not in ("ok", "skipped_done")}
write_receipt(STAGE, "ok" if not bad else "failed", model=MODEL, pages_expected=len(rows),
              outcomes=dict(__import__("collections").Counter(results.values())), problem_pages=bad,
              spent_this_run_usd=round(spent[0], 6), budget_usd=BUDGET, budget_committed_usd=ledger.update(), prompt_sha256=PROMPT_HASH,
              reason=None if not bad else "some pages errored/failed to parse; re-run this stage (done pages are skipped)",
              summary=f"{len(rows) - len(bad)}/{len(rows)} pages read; ${spent[0]:.2f} this run")

sys.exit(1 if bad else 0)
