"""One input inventory for email and direct-PDF ClamAV admission."""
from pathlib import Path


def inventory(run, intake):
    # Preserve the spelling passed to clamscan (/var versus /private/var on
    # macOS); use resolved paths only for the containment check.
    run=Path(run).absolute()
    def entry(directory,name,checksum,attachment):
        if not isinstance(name,str) or not name or name in ('.','..') or any(c in name for c in ('/','\\','\x00','\n','\r')):
            raise ValueError('admission requires a filename without path components')
        path=run/directory/name
        if path.is_symlink() or not path.resolve().is_relative_to(run.resolve()):raise ValueError('admission input escapes the run folder')
        return path,checksum,attachment
    source=intake['input'];direct=source.get('kind')=='pdf_upload'
    inputs=[entry('input',source['file'],source['sha256'],direct)]
    if direct:
        if intake.get('attachments'):raise ValueError('a direct PDF run must contain exactly one source')
    else:
        inputs.extend(entry('staging',a['staged_as'],a['sha256'],True) for a in intake['attachments'])
        # every message body that will be published (top-level and nested emails) is scanned as its own file: a mail
        # scanner may not decode every nested body inside the email file, and a body is never an attachment
        inputs.extend(entry('staging',name,checksum,False) for name,checksum,_ in message_bodies(run))
    return inputs


def message_bodies(run):
    """(file name, sha256, text bytes) for each message body in the intake manifest, as it will be published."""
    import hashlib,json
    path=Path(run)/'manifest'/'email_thread.json'
    if not path.exists():return []
    out=[]
    for k,m in enumerate(json.loads(path.read_text()),1):
        data=(m.get('body') or '').encode('utf-8')
        if data:out.append((f'message_body_{k:03d}.txt',hashlib.sha256(data).hexdigest(),data))
    return out


def write_message_bodies(run):
    for name,_,data in message_bodies(run):(Path(run)/'staging'/name).write_bytes(data)
