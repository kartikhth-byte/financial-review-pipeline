#!/usr/bin/env python3
"""A1 Intake: parse the .eml, split the quoted thread into dated messages, stage (not admit) attachments."""
import email, json, re, sys, shutil
from email import policy
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta
from common import D, EXPECTED, sha256_file, write_receipt

emls = sorted(D["input"].glob("*.eml"))
if len(emls) != 1:
    write_receipt("a1_intake", "failed", reason=f"expected exactly 1 .eml in {D['input']}, found {len(emls)}"); sys.exit(1)
eml = emls[0]; eml_sha = sha256_file(eml)
try:
    msg = email.message_from_bytes(eml.read_bytes(), policy=policy.default)
except Exception as e:
    write_receipt("a1_intake", "failed", reason=f"MIME parse error: {e}"); sys.exit(1)

IST = timezone(timedelta(hours=5, minutes=30))
def parse_sent(s):
    s = s.strip()
    for fmt in ("%d %B %Y %H:%M IST", "%d %b %Y %H:%M IST"):
        try: return datetime.strptime(s, fmt).replace(tzinfo=IST).isoformat()
        except ValueError: pass
    try: return parsedate_to_datetime(s).isoformat()
    except Exception: return None

body = msg.get_body(preferencelist=("plain",))
if body is None:
    write_receipt("a1_intake", "failed", reason="no text/plain body"); sys.exit(1)
text = body.get_content().replace("\r\n", "\n")
parts = re.split(r"\n-{3,}\s*Original Message\s*-{3,}\n", text)
messages = []
top_date = parsedate_to_datetime(msg["Date"]).isoformat() if msg["Date"] else None
messages.append({"position_in_file": 0, "from": str(msg["From"]), "to": str(msg["To"]), "sent": top_date, "sent_raw": str(msg["Date"]),
                 "subject": str(msg["Subject"]), "message_id": str(msg["Message-ID"]), "body": parts[0].strip(), "source": "eml_headers"})
for i, p in enumerate(parts[1:], 1):
    hdr, _, rest = p.partition("\n\n")
    h = dict((k.strip().lower(), v.strip()) for k, v in (l.split(":", 1) for l in hdr.splitlines() if ":" in l))
    messages.append({"position_in_file": i, "from": h.get("from"), "to": h.get("to"), "sent": parse_sent(h.get("sent", "")),
                     "sent_raw": h.get("sent"), "subject": h.get("subject"), "message_id": f"{msg['Message-ID']}#quoted-{i}",
                     "body": rest.strip(), "source": "quoted_block"})
bad = [m["position_in_file"] for m in messages if not m["sent"]]
if bad:
    write_receipt("a1_intake", "failed", reason=f"could not parse sent date for quoted messages {bad}"); sys.exit(1)
thread = sorted(messages, key=lambda m: datetime.fromisoformat(m["sent"]).timestamp())
for n, m in enumerate(thread, 1): m["chronological_order"] = n; m["msg_key"] = f"M{n}"
thread[-1]["is_latest"] = True
(D["manifest"] / "email_thread.json").write_text(json.dumps(thread, indent=1, ensure_ascii=False))

atts = []
for part in msg.walk():
    fn = part.get_filename()
    if not fn: continue
    data = part.get_payload(decode=True) or b""
    safe = f"{len(atts)+1:03d}_" + re.sub(r"[^\w.\-]", "_", fn)
    out = D["staging"] / safe; out.write_bytes(data)
    atts.append({"filename": fn, "staged_as": out.name, "content_type": part.get_content_type(), "bytes": len(data), "sha256": sha256_file(out)})
if not atts:
    write_receipt("a1_intake", "failed", reason="no attachments found"); sys.exit(1)
write_receipt("a1_intake", "ok", input={"file": eml.name, "bytes": eml.stat().st_size, "sha256": eml_sha,
              "matches_supplied_test_input": eml_sha == EXPECTED["eml_sha256"]},
              messages=[{k: m[k] for k in ("msg_key", "sent", "from", "subject", "source")} for m in thread],
              attachments=atts, summary=f"{len(thread)} messages, {len(atts)} attachment(s) staged, NOT yet admitted")
