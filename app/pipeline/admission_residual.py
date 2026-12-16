"""Rescan an email with its flagged attachments removed.

With mail scanning, ClamAV flags the email file whenever anything inside it matches, so an infected
attachment also puts an alert on the email. The alert on the email may be cleared only by evidence that
the rest of the email is clean: we build a copy of the email in which exactly the attachments that were
themselves flagged (identified by the hash of their bytes) are emptied, scan that copy with the same
scanner and settings, and accept it only if the scanner explicitly reports it clean. Equal signature names
prove nothing about where the alert came from.
"""
import email
import email.policy
import hashlib
import json


def is_body(part):
    """A message body part (the same rule intake uses): text/plain or text/html, not marked as an attachment,
    without a file name. Body parts are never removed, whatever their bytes: an alert in a body must stay."""
    disposition = (part.get_content_disposition() or '').lower()
    return part.get_content_type() in ('text/plain', 'text/html') and disposition != 'attachment' and not part.get_filename()


def build(container, flagged_hashes, target):
    """Write the residual email; return the list of removed parts (MIME position, hash and filename).
    Only attachment parts are emptied, and only when their bytes match a flagged attachment; a body part with
    the same bytes as a flagged attachment stays in, so the residual scan still sees it."""
    message = email.message_from_bytes(container.read_bytes(), policy=email.policy.compat32)
    removed = []
    for position, part in enumerate(message.walk()):
        if part.is_multipart():
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        digest = hashlib.sha256(payload).hexdigest()
        if digest in flagged_hashes and not is_body(part):
            removed.append({'sha256': digest, 'filename': part.get_filename(), 'position': position})
            part.set_payload('')
            del part['Content-Transfer-Encoding']
            part['X-Removed-By-Admission'] = 'flagged attachment removed for residual scan'
    target.write_bytes(message.as_bytes())
    return removed


def verdict(log, path):
    prefix = str(path) + ': '
    results = [line[len(prefix):] for line in log.splitlines() if line.startswith(prefix)]
    return results[0] if len(results) == 1 else 'NO UNIQUE RESULT (not confirmed clean)'


def record(folder, data):
    (folder / 'residual_scan.json').write_text(json.dumps(data, indent=2))
