"""Bounded, in-memory normalization. Admission still scans the original and each child."""

import io
import stat
import struct
import zipfile
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import Parser
from email.utils import format_datetime, formataddr
from hashlib import sha256
from pathlib import PurePosixPath

OLE = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_FILES = 256
MAX_BYTES = 128 * 1024 * 1024
MAX_DEPTH = 5


def outlook(data):
    """Read Outlook MAPI mail properties, recipients, embedded mail and by-value attachments."""
    import olefile

    if len(data) > MAX_BYTES:
        raise ValueError("Outlook message exceeds the input limit")
    with olefile.OleFileIO(io.BytesIO(data), raise_defects=olefile.DEFECT_INCORRECT) as ole:
        paths = ole.listdir(streams=True, storages=True)
        if len(paths) > 8192:
            raise ValueError("Outlook property limit exceeded")
        remaining = MAX_BYTES

        def read(path):
            nonlocal remaining
            if not ole.exists(path):
                return None
            size = ole.get_size(path)
            if size > remaining:
                raise ValueError("Outlook expanded property limit exceeded")
            remaining -= size
            chunk = ole.openstream(path).read()
            if len(chunk) != size:
                raise ValueError("Incomplete Outlook property")
            return chunk

        def decode(root, depth):
            if depth > MAX_DEPTH:
                raise ValueError("Too many nested Outlook messages")
            props = read(root + ["__properties_version1.0"])
            offset = 24 if depth else 32
            if not props or len(props) < offset:
                raise ValueError("Missing Outlook property header")

            def fixed(buf, start, tag, default=0):
                for i in range(start, len(buf) - 15, 16):
                    if struct.unpack_from("<I", buf, i)[0] == tag:
                        return struct.unpack_from("<Q" if (tag & 65535) == 64 else "<I", buf, i + 8)[0]
                return default

            cp = fixed(props, offset, 0x3FFD0003, 1252)
            codec = "utf-8" if cp == 65001 else "cp" + str(cp)

            def value(tag, where=root):
                for kind, enc in [("001F", "utf-16-le"), ("001E", codec)]:
                    raw = read(where + ["__substg1.0_" + tag + kind])
                    if raw is not None:
                        return raw.decode(enc).rstrip(chr(0))
                return ""

            if not value("001A").startswith("IPM.Note"):
                raise ValueError("Unsupported Outlook item type. Expected a mail message")
            m = EmailMessage(policy=policy.default)
            headers = Parser(policy=policy.default).parsestr(value("007D"), headersonly=True)
            for k in (
                "From",
                "To",
                "Cc",
                "Bcc",
                "Reply-To",
                "Subject",
                "Date",
                "Message-ID",
                "References",
                "In-Reply-To",
            ):
                if headers.get(k):
                    m[k] = str(headers[k])
            for k, v in [
                ("Subject", value("0037")),
                ("Message-ID", value("1035")),
                ("In-Reply-To", value("1042")),
                ("References", value("1039")),
            ]:
                if k not in m and v:
                    m[k] = v
            if "From" not in m:
                sender = value("5D01") or value("0C1F") or value("0065")
                name = value("0C1A") or value("0042")
                if name or sender:
                    m["From"] = formataddr((name, sender)) if sender else name
            stamp = fixed(props, offset, 0x00390040)
            if stamp and "Date" not in m:
                m["Date"] = format_datetime(
                    datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=stamp // 10)
                )

            def children(prefix):
                return sorted(p for p in paths if p[:-1] == root and p[-1].startswith(prefix))

            recipients = children("__recip_version1.0_#")
            attachments = children("__attach_version1.0_#")
            if (len(recipients), len(attachments)) != struct.unpack_from("<II", props, 16) or len(
                attachments
            ) > MAX_FILES:
                raise ValueError("Outlook recipient or attachment inventory mismatch")
            addresses = {"To": [], "Cc": [], "Bcc": []}
            for recipient in recipients:
                fields = read(recipient + ["__properties_version1.0"]) or b""
                key = {1: "To", 2: "Cc", 3: "Bcc"}.get(fixed(fields, 8, 0x0C150003))
                addr = value("39FE", recipient) or value("3003", recipient)
                if not key or not addr:
                    raise ValueError("Unresolved Outlook recipient")
                addresses[key].append(formataddr((value("3001", recipient), addr)))
            for k, addrs in addresses.items():
                if addrs and k not in m:
                    m[k] = ", ".join(addrs)
            plain = value("1000")
            rich = value("1013")
            if not rich:
                raw = read(root + ["__substg1.0_10130102"])
                if raw:
                    charset = fixed(props, offset, 0x3FDE0003, 65001)
                    rich = raw.decode("utf-8-sig" if charset == 65001 else "cp" + str(charset)).rstrip(
                        chr(0)
                    )
            if not plain and not rich and ole.exists(root + ["__substg1.0_10090102"]):
                raise ValueError("Outlook RTF-only body requires conversion")
            if plain or not rich:
                m.set_content(plain)
            if rich:
                if plain:
                    m.add_alternative(rich, subtype="html")
                else:
                    m.set_content(rich, subtype="html")
            for i, att in enumerate(attachments, 1):
                filename = value("3707", att) or value("3704", att) or f"attachment-{i}"
                embedded = att + ["__substg1.0_3701000D"]
                if ole.exists(embedded):
                    m.add_attachment(decode(embedded, depth + 1), filename=filename)
                    continue
                body = read(att + ["__substg1.0_37010102"])
                if body is None:
                    raise ValueError("Outlook attachment data missing or linked externally")
                mime = value("370E", att) or "application/octet-stream"
                import re

                if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime) or mime.lower().startswith(
                    ("message/", "multipart/")
                ):
                    mime = "application/octet-stream"
                main, sub = mime.split("/")
                m.add_attachment(body, maintype=main, subtype=sub, filename=filename)
            return m

        message = decode([], 0)
        # Python otherwise picks random MIME boundaries during serialization.
        # Cover alternatives and embedded mail too, but never give a
        # message/rfc822 wrapper a multipart Content-Type parameter.
        source = sha256(data).digest()
        for ordinal, part in enumerate(message.walk()):
            if part.get_content_maintype() == "multipart":
                boundary = sha256(source + ordinal.to_bytes(8, "big")).hexdigest()
                part.set_boundary("=_" + boundary)
        return message


def envelope(data):
    from email.parser import BytesParser

    if data.startswith(OLE):
        return outlook(data)
    return BytesParser(policy=policy.default).parsebytes(data)


def expand(files, detect):
    """Keep container records, never write to archive paths, share limits across the delivery."""
    output = []
    seen = {f["sha256"]: f["part"] for f in files if f.get("sha256") and f.get("outcome") == "staged"}
    count = total = 0

    def visit(parent, depth):
        nonlocal count, total
        if parent["detected_type"] != "zip" or parent["outcome"] != "staged":
            return
        if depth >= MAX_DEPTH:
            parent["archive_issue"] = "archive nesting limit reached"
            return
        try:
            with zipfile.ZipFile(io.BytesIO(parent["data"])) as z:
                entries = z.infolist()
                if count + len(entries) > MAX_FILES:
                    parent["archive_issue"] = f"archive member limit exceeded ({len(entries)} entries)"
                    return
                count += len(entries)
                for i, entry in enumerate(entries, 1):
                    name = entry.filename
                    key = parent["part"] + "!" + str(i)
                    row = dict(
                        part=key,
                        filename=name,
                        archive_parent=parent["part"],
                        archive_index=i,
                        archive_path=[*parent.get("archive_path", []), parent["filename"]],
                        carrier_message=parent.get("carrier_message"),
                        declared_type=None,
                        detected_type="unknown_binary",
                        bytes=entry.file_size,
                        sha256=None,
                        data=b"",
                        outcome="excluded",
                        reason=None,
                    )
                    output.append(row)
                    path = PurePosixPath(name.replace("\\", "/"))
                    if entry.is_dir():
                        row["reason"] = "archive directory"
                    elif (
                        path.is_absolute()
                        or ".." in path.parts
                        or ":" in name
                        or not name
                        or stat.S_ISLNK(entry.external_attr >> 16)
                    ):
                        row["reason"] = "unsupported archive path or link"
                    elif entry.flag_bits & 1:
                        row["reason"] = "encrypted archive member"
                    elif total + entry.file_size > MAX_BYTES or entry.file_size > 250 * max(
                        entry.compress_size, 1
                    ):
                        row["reason"] = "archive expansion limit"
                    elif entry.file_size == 0:
                        row["reason"] = "empty archive member"
                    else:
                        total += entry.file_size
                        try:
                            with z.open(entry) as stream:
                                raw = stream.read(entry.file_size + 1)
                            if len(raw) != entry.file_size:
                                raise ValueError("size mismatch")
                        except (
                            ValueError,
                            OSError,
                            RuntimeError,
                            NotImplementedError,
                            zipfile.BadZipFile,
                            EOFError,
                        ):
                            row["reason"] = "archive member could not be decoded or verified"
                            continue
                        digest = sha256(raw).hexdigest()
                        row.update(data=raw, sha256=digest, detected_type=detect(raw, name))
                        if digest in seen:
                            row.update(outcome="duplicate", reason="same bytes as part " + seen[digest])
                        else:
                            seen[digest] = key
                            row.update(outcome="staged")
                            visit(row, depth + 1)
                parent["archive_entries"] = len(entries)
        except (OSError, ValueError, zipfile.BadZipFile, EOFError):
            parent["archive_issue"] = "invalid archive directory"

    for item in files:
        visit(item, 0)
    return output
