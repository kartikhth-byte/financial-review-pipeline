"""Generate a miniature, genuine CFB v3 mail container without a desktop Outlook dependency."""

from struct import pack, pack_into


def native_message():
    def text(tag, value):
        return "__substg1.0_" + tag + "001F", value.encode("utf-16le")

    def mail(subject, body, files, embedded=False):
        properties = bytearray(24 if embedded else 32)
        pack_into("<I", properties, 20, len(files))
        tree = {"__properties_version1.0": bytes(properties)}
        tree.update(
            [
                text("001A", "IPM.Note"),
                text("0037", subject),
                text("1000", body),
                text(
                    "007D",
                    "From: Dana <dana@example.org>\r\nTo: Lee <lee@example.org>\r\n"
                    "Date: Wed, 2 Dec 2026 18:30:00 +0000\r\nMessage-ID: <" + subject + "@example.org>\r\n",
                ),
            ]
        )
        for n, (name, content) in enumerate(files):
            attachment = dict([text("3707", name)])
            if isinstance(content, dict):
                attachment["__substg1.0_3701000D"] = content
            else:
                attachment.update([text("370E", "text/plain")])
                attachment["__substg1.0_37010102"] = content
            tree[f"__attach_version1.0_#{n:08X}"] = attachment
        return tree

    inner = mail("Earlier", "Initial estimate.", [("sales.txt", b"South 4200")], True)
    files = mail("Revised", "Please reconcile.", [("sales.txt", b"North 3100"), ("previous.msg", inner)])
    free, end = 0xFFFFFFFF, 0xFFFFFFFE
    entries, mini, stream = [], [], bytearray()

    def add(name, node):
        index = len(entries)
        item = bytearray(128)
        entries.append(item)
        raw = (name + "\0").encode("utf-16le")
        item[: len(raw)] = raw
        storage = isinstance(node, dict)
        pack_into(
            "<HBBIII", item, 64, len(raw), 5 if not index else (1 if storage else 2), 1, free, free, free
        )
        if storage:
            prev = None
            for key, val in sorted(node.items(), key=lambda pair: (len(pair[0]), pair[0].upper())):
                child = add(key, val)
                if prev is None:
                    pack_into("<I", item, 76, child)
                else:
                    pack_into("<I", entries[prev], 72, child)
                prev = child
        else:
            count = (len(node) + 63) // 64
            pack_into("<IQ", item, 116, len(mini), len(node))
            mini.extend(list(range(len(mini) + 1, len(mini) + count)) + [end])
            stream.extend(node.ljust(64 * count, b"\0"))
        return index

    add("Root Entry", files)
    dirs = (len(entries) + 3) // 4
    sectors = (len(stream) + 511) // 512
    pack_into("<IQ", entries[0], 116, dirs + 2, len(stream))
    fat = (
        [0xFFFFFFFD]
        + list(range(2, dirs + 1))
        + [end, end]
        + list(range(dirs + 3, dirs + 2 + sectors))
        + [end]
    )
    header = bytearray(512)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, dirs + 1, 1, end, 0)
    pack_into("<109I", header, 76, 0, *([free] * 108))

    def table(values):
        return pack("<128I", *(values + [free] * (128 - len(values))))

    return (
        bytes(header)
        + table(fat)
        + b"".join(entries).ljust(dirs * 512, b"\0")
        + table(mini)
        + stream.ljust(sectors * 512, b"\0")
    )
