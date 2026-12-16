#!/usr/bin/env python3
"""Build test emails for the failure demos from the supplied one. Usage: make_email.py <supplied.eml> <kind> <out.eml>
kinds: eicar  (adds the standard EICAR anti-virus test file as a second attachment)
       corrupt_pdf (replaces the first PDF with its first half: a truncated, unreadable PDF)"""
import email, re, sys
from email import policy
src, kind, out = sys.argv[1:4]
msg = email.message_from_bytes(open(src, "rb").read(), policy=policy.default)
if kind == "eicar":
    # The industry-standard harmless test string every scanner must detect (assembled here so this script itself is not flagged).
    eicar = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    msg.add_attachment(eicar.encode(), maintype="application", subtype="octet-stream", filename="invoice_scan.com")
elif kind == "corrupt_pdf":
    for part in msg.walk():
        if part.is_multipart():continue
        data=part.get_payload(decode=True) or b''
        if not (part.get_filename() or part.get_content_disposition()=='attachment' or part.get_content_type()=='application/pdf'):
            continue
        if re.match(rb'%PDF-\d+\.\d+',data.lstrip()):
            part.set_content(data[:len(data)//2], maintype="application", subtype="pdf",
                             filename=part.get_filename() or "document.pdf")
            break
    else:sys.exit("No PDF in this email")
else: sys.exit("unknown kind")
del msg["Message-ID"]; msg["Message-ID"] = f"<demo-{kind}@pipeline.test>"
open(out, "wb").write(msg.as_bytes(policy=policy.default)); print("wrote", out)
