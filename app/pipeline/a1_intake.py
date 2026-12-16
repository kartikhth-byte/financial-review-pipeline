#!/usr/bin/env python3
"""A1 Intake: any email layout, 0..N attachments. Records every MIME part and what happened to it.

The thread is split by the generic rules in email_thread.py (Outlook, Gmail, Apple, forwarded,
quoted, localised headers). A date that cannot be fully trusted is kept and flagged, never
fatal. Attachments are staged (not admitted); empty or duplicate parts are listed with a reason.
"""
import json
import re
import sys
from common import D, sha256_file, write_receipt, prepare_run

if __name__ == "__main__":
    prepare_run()
import email_thread as E

emls = sorted(p for p in D["input"].iterdir() if p.is_file() and p.suffix.lower() in ('.eml','.msg')) if D["input"].exists() else []
if len(emls) != 1:
    write_receipt("a1_intake", "failed", reason=f"one email file is processed per run; found {len(emls)} in {D['input'].name}/")
    sys.exit(1)
eml = emls[0]
try:
    from source_loaders import EmailLoader
    loader=EmailLoader(eml)
    messages=loader.load()
    parsed=dict(loader.envelope,messages=[dict(m.metadata,body=m.page_content) for m in messages])
except E.NotAnEmail as error:  # refused with its reason: not an email, or MIME parts cannot be separated reliably
    write_receipt("a1_intake", "failed", reason=f"refused: {error}", reason_code='not_a_usable_email')
    sys.exit(1)
except Exception as error:
    write_receipt("a1_intake", "failed", reason=f"email could not be parsed: {type(error).__name__}: {error}")
    sys.exit(1)

thread = []
for m in sorted(parsed['messages'], key=lambda m: m['chronological_order']):
    thread.append({
        'msg_key': m['msg_key'], 'chronological_order': m['chronological_order'], 'position_in_file': m['position_in_file'],
        'is_latest': m['is_latest'], 'message_id': m['message_id'], 'sent': m['date']['utc'], 'sent_raw': m['sent_raw'],
        'sent_local': m['date']['local'], 'sent_status': m['date']['status'], 'order_basis': m['order_basis'],
        **({'sent_note': m['date']['reason']} if m['date'].get('reason') else {}),
        **({'sent_candidates_utc': m['date']['candidates_utc']} if m['date'].get('candidates_utc') else {}),
        **({'sent_readings': m['date']['readings']} if m['date'].get('readings') else {}),
        'from': m['from'], 'to': m['to'], 'cc': m['cc'], 'bcc': m['bcc'], 'reply_to': m.get('reply_to'),
        'subject': m['subject'], 'body': m['body'],
        'quoted_by': m.get('quoted_by'), 'file_policy_hold': m.get('file_policy_hold', False),
        'alternative_differences': m.get('alternative_differences', []),
        'unresolved_visibility': m.get('unresolved_visibility', False),
        'hidden_text_removed': m.get('hidden_text_removed', False),
        'raw_headers':m.get('raw_headers',''), 'reply_headers':m.get('reply_headers',{}),
        'reply_parent_id':m.get('reply_parent_id'),
        'thread_split_confidence':m.get('thread_split_confidence','uncertain'),
        'source': m['source'], 'split_marker': m['split_marker'], 'quote_depth': m['quote_depth'],
        **({'nested_part': m['nested_part']} if m.get('nested_part') else {}),
    })
(D["manifest"] / "email_thread.json").write_text(json.dumps(thread, indent=1, ensure_ascii=False))

staged = []
for a in parsed['attachments']:
    rec = {k: v for k, v in a.items() if k != 'data'}
    if a['outcome'] == 'staged':
        safe = f"{len(staged) + 1:03d}_" + (re.sub(r"[^\w.\-]", "_", a['filename'])[:120] or 'attachment')
        (D["staging"] / safe).write_bytes(a['data'])
        if sha256_file(D["staging"] / safe) != a['sha256']:
            write_receipt("a1_intake", "failed", reason=f"staged copy of {a['filename']} differs from the email bytes"); sys.exit(1)
        rec['staged_as'] = safe
        staged.append(rec)
    rec.setdefault('staged_as', None)
    a['record'] = rec
(D["manifest"] / "mime_parts.json").write_text(json.dumps(parsed['parts'], indent=1, ensure_ascii=False))
attachments = [a['record'] for a in parsed['attachments']]
(D["manifest"] / "attachments.json").write_text(json.dumps(attachments, indent=1, ensure_ascii=False))
problems = parsed['problems']
write_receipt("a1_intake", "ok",
              input={"file": eml.name, "kind": "email", "bytes": eml.stat().st_size, "sha256": sha256_file(eml)},
              top_headers=parsed['top_headers'], body_source=parsed['body_source'],
              messages=[{k: m[k] for k in ("msg_key", "sent", "sent_status", "from", "subject", "source", "split_marker", "thread_split_confidence")} for m in thread],
              attachments=[a for a in attachments if a['staged_as']], not_staged=[a for a in attachments if not a['staged_as']],
              mime_parts=len(parsed['parts']), problems=problems,
              summary=f"{len(thread)} message(s), {len(staged)} attachment(s) staged, {len(attachments) - len(staged)} not staged "
                      f"(listed with reasons), {len(problems)} flag(s); NOT yet admitted")
