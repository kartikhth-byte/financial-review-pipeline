"""Physical note boundaries. Entries refer only to the authorized source rows."""

from collections import defaultdict
from dataclasses import dataclass
import re

from .references import (
    CONTINUED,
    LEGEND,
    MONTH,
    NUMBERED,
    clean_marker,
    heading_title,
    physical_title,
    masked,
    split_headings,
)

FURNITURE = re.compile(
    r"(?i)^(?:\d{1,4}\s+)?(?:annual (?:financial )?(?:reports?|accounts|statements)|"
    r"notes to (?:the )?(?:consolidated )?(?:financial statements|accounts)|"
    r"(?:for the )?year ended|[(]?expressed in\b|page \d+\b)"
)
NOTE_RANGE = re.compile(
    r"(?i)\bnotes\s+(?:set out\s+)?on\s+pages\s+(\d{1,7})\s*(?:to|[-–—])\s*(\d{1,7})"
    r"\s+(?:form|are)\s+(?:an?\s+)?(?:integral\s+)?part of (?:these|the) (?:accounts|financial statements)\b"
)
MERGED = re.compile(r"^(.{3,60}?)\s+(?:The (?:Group|Company|Trust|Board)|We)\s+[a-z]{3,}\b")
NOTES_AREA = re.compile(
    r"(?i)\bnotes to (?:the )?(?:consolidated )?(?:financial statements|accounts)\b"
)
PART = re.compile(r"(?i)^\(?([a-z]|[ivxlcdm]{2,6})\)\s+(.+)")
NON_NOTES = re.compile(
    r"(?i)\b(?:board assurance|risk (?:register|matrix)|postal address|registered office)\b"
)
ADDRESS_TITLE = re.compile(r"(?i)\b(?:street|road|avenue|boulevard|lane|suite|postcode)\b")
MONTH_OR_DATE = re.compile(r"(?i)^(?:days?|months?|years?|weeks?|per cent|million|thousand)\b")


@dataclass(frozen=True)
class Line:
    page: int
    y: float
    height: float
    key: str
    text: str
    table: bool


@dataclass(frozen=True)
class Anchor:
    page: int
    index: int
    key: str
    target: str
    title: str
    continued: bool
    inline: bool


def source_lines(row, layout):
    """Recover physical lines by verified offsets. Never concatenate across files."""
    key = row["source_id"]
    table = row["kind"] == "table_row"
    text = masked(row["text"])
    page = row["page"]
    if layout:
        for pg, y, h, a, b in layout:
            if pg not in (row.get("pages") or [page]) or not 0 <= a < b <= len(text):
                raise ValueError("Invalid reference layout")
            line = clean_marker(text[a:b])
            if line:
                yield Line(pg, y, h, key, line, table)
        return
    for raw in row["text"].splitlines():
        marker = re.match(r"^\[(?:continues on )?PDF page (\d+)\]", raw, re.I)
        if marker and int(marker[1]) in (row.get("pages") or []):
            page = int(marker[1])
        line = clean_marker(masked(raw))
        if line:
            yield Line(page, 0, 0, key, line, table)


def titles(line, text):
    """Reject captions, margin text and prose before inferring a bare note number."""
    m = NUMBERED.match(text)
    if not m or (m[1] or "note").lower() != "note" or not m[2][0].isdigit():
        return
    tail = text[m.end() :].lstrip(" .:–—-)")
    if (
        not tail
        or not tail[0].isupper()
        or MONTH.match(tail)
        or MONTH_OR_DATE.match(tail)
        or FURNITURE.match(text)
        or LEGEND.match(text)
        or ADDRESS_TITLE.search(tail)
        or re.match(r"^(?:19|20)\d{2}\b", text)
        or re.search(r"\.{2,}|…", text)
    ):
        return
    merged = MERGED.match(tail)
    if merged and heading_title(merged[1]) and not line.table:
        yield m[2], merged[1].casefold(), False, len(tail.split()) >= 10
        return
    if line.table and not m[1] and not (tail.isupper() or CONTINUED.search(tail)):
        return
    # A year-end date is common in typed NHS-style titles. It isn't a TOC locator.
    if m[1] and re.search(r"\b(?:19|20)\d{2}(?:/\d{2,4})?$", tail):
        if heading_title(tail):
            yield m[2], tail.casefold(), False, False
        return
    # Some compound titles start with a preposition followed by a hyphen.
    # Preserve the on-disk pointer grammar and recognise these only as anchors.
    if m[1] and physical_title(tail) and not heading_title(tail):
        yield m[2].casefold(), tail.casefold(), False, False
        return
    for kind, target, title, cont, inline in split_headings(text):
        if kind == "note":
            yield target, title.rstrip(" –—-"), cont, inline


def child_of(target, parent):
    return target.startswith((parent + ".", parent + "("))


def next_number(target):
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(?:\(([a-z0-9]+)\))*", target)
    if not m or len(target) > 100:
        return None
    if m[2]:
        last = m[2]
        if target.count("(") > 1:
            roman = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x")
            if last in roman[:-1]:
                return target[: target.rfind("(")] + "(" + roman[roman.index(last) + 1] + ")"
        if len(last) == 1 and last.isalpha():
            return target[:-2] + chr(ord(last) + 1) + ")"
        return None
    prefix, _, number = target.rpartition(".")
    return (prefix + "." if prefix else "") + str(int(number) + 1)


def forward_boundary(target, other):
    """Compare at the first differing level, allowing skipped sibling numbers."""
    def parts(label):
        return re.findall(r"\d+|[a-z]+", label)
    roman = "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split()
    for index, (a, b) in enumerate(zip(parts(target), parts(other))):
        if a == b:
            continue
        if a.isdecimal() and b.isdecimal():
            return len(a) <= 100 and len(b) <= 100 and int(a) < int(b)
        if (index > target.count(".") + 1 or len(a) > 1 or len(b) > 1) and a in roman and b in roman:
            return roman.index(a) < roman.index(b)
        return len(a) == len(b) == 1 and a.isalpha() and b.isalpha() and a < b
    return False


class NoteIndex:
    def __init__(self, corpus, indices):
        self.lines = defaultdict(list)
        self.by_doc = defaultdict(list)
        self.anchors = defaultdict(list)
        self.last = defaultdict(int)
        self.area = defaultdict(set)
        self.ranges = {}
        declarations = defaultdict(set)
        layouts = self.layouts = getattr(corpus, "navigation_layout", {})
        for d, p in getattr(corpus, "pages", {}):
            self.last[d] = max(self.last[d], p)
        for key, row in corpus.rows.items():
            if (
                key in getattr(corpus, "blocked", ())
                or not row.get("page")
                or row["kind"] in ("message", "figure", "cell", "page_note")
            ):
                continue
            d = row["document_id"]
            if (
                row["kind"] == "ocr_only_text"
                and "text seen only by OCR" in row["text"].split("]")[0]
            ):
                continue  # an OCR supplement cannot create a heading over the native layer
            if row["kind"] == "text_section":
                declarations[d].update(NOTE_RANGE.findall(masked(row["text"])))
            header = row["text"].partition("]\n")[0] if row["text"].startswith("[") else ""
            if NOTES_AREA.search(header):
                self.area[d].add(row["page"])
            for line in source_lines(row, layouts.get(key)):
                self.last[d] = max(self.last[d], line.page)
                if (d, line.page) not in indices and not FURNITURE.match(line.text):
                    self.lines[d, line.page].append(line)
        for dp in sorted(self.lines):
            self.lines[dp].sort(key=lambda line: line.y)
        for d in self.last:
            # A report's own statement of the notes span can close the last
            # note. Never infer missing or multiply printed physical folios.
            if len(declarations[d]) == 1:
                lo, hi = map(int, next(iter(declarations[d])))
                labels = defaultdict(list)
                for p, value in getattr(corpus, "labels", {}).get(d, {}).items():
                    if value is not None:
                        labels[str(value)].append(p)
                if 0 <= hi - lo < len(labels) and all(
                    len(labels[str(n)]) == 1 for n in range(lo, hi + 1)
                ):
                    physical = [labels[str(n)][0] for n in range(lo, hi + 1)]
                    if physical == list(range(physical[0], physical[-1] + 1)):
                        self.ranges[d] = (physical[0], physical[-1])
            self._index(d)

    def _index(self, d):
        candidates = []
        typed = set()
        typed_pages = set()
        area = self.ranges.get(d)
        if area is None and len(self.area[d]) >= 3:
            area = min(self.area[d]), max(self.area[d])
        for doc, p in sorted(self.lines):
            if doc != d or (area and not area[0] <= p <= area[1]):
                continue
            lines = self.lines[d, p]
            # Body prose mentioning a registered office does not demote an
            # entire financial note. Require a competing heading, not a phrase.
            other = any(NON_NOTES.search(x.text) and len(x.text.split()) <= 8
                        and not x.text.endswith(".") for x in lines[:4])
            for i, line in enumerate(lines):
                text = line.text
                # A duplicated marginal subsection number can precede the title.
                text = re.sub(r"(?i)^(\d+)\s+(?=note\s+\d+(?:\.\d+)*\.\1\b)", "", text)
                if (
                    re.fullmatch(r"(?i)(?:note\s+)?\d+(?:\.\d+)*", text)
                    and i + 1 < len(lines)
                    and not line.table
                ):
                    if line.key != lines[i + 1].key or line.height:
                        continue
                    text += " " + lines[i + 1].text
                if (
                    not line.height
                    and i + 1 < len(lines)
                    and re.fullmatch(r"(?i)[. …]*(?:[a-z]-)?\d{1,5}", lines[i + 1].text)
                ):
                    continue
                explicit = text.lower().startswith("note ")
                if other and not explicit:
                    continue
                for target, title, cont, inline in titles(line, text):
                    if explicit:
                        typed_pages.add(p)
                        typed.add(target.split(".")[0].split("(")[0])
                    candidates.append(
                        (Anchor(p, i, line.key, target, title, cont, inline), explicit)
                    )
        # Do not use a risk-register row as a substitute for an explicitly
        # numbered note (including a document that only has Note N.1).
        styles = defaultdict(set)
        for a, explicit in candidates:
            line = self.lines[d, a.page][a.index]
            if not explicit and line.height:
                styles[round(line.height, 1)].add(a.page)
        by_position = defaultdict(list)
        dominant = max(map(len, styles.values()), default=0)
        # An appendix may repeat several notes in a different style on one
        # page. Prefer an established run of headings over those extracts.
        bare_series = dominant >= 4 and dominant > 2 * len(typed_pages)
        for a, explicit in candidates:
            line = self.lines[d, a.page][a.index]
            root = a.target.split(".")[0].split("(")[0]
            if explicit and bare_series:
                continue
            if not explicit and not bare_series and (root in typed or len(typed) >= 3):
                continue
            if not explicit and line.height and not a.continued:
                family = styles[round(line.height, 1)]
                if (
                    dominant >= 4
                    and len(family) * 2 < dominant
                    and not line.text.isupper()
                    and not (
                        a.index == 0 and a.inline and MERGED.match(line.text.split(" ", 1)[-1])
                    )
                ):
                    continue
            by_position[a.page, a.index].append(a)
        parent = part = None
        part_height = 0
        for doc, p in sorted(self.lines):
            if d != doc:
                continue
            for i, line in enumerate(self.lines[d, p]):
                for a in by_position[p, i]:
                    self._add(d, a)
                    if "(" not in a.target:
                        if parent != a.target:
                            part = None
                        parent = a.target
                    else:
                        part = a.target
                        part_height = line.height
                sub = PART.match(line.text)
                if not sub or not parent or line.table:
                    continue
                label, title = sub[1].lower(), sub[2]
                cont = CONTINUED.search(title)
                if cont:
                    title = title[: cont.start()]
                if not heading_title("Part " + title) or not title or not title[0].isupper():
                    # A footnote can be a paragraph, with no separate title.
                    # Require both a matching table marker and a local
                    # parent before the next number on this physical page.
                    parent_here = [a for a in self.anchors[d, parent] if a.page == p and a.index < i]
                    if (not part and parent_here and line.height and len(title.split()) >= 5
                            and any(x.table and re.match(r"^\(" + re.escape(label) + r"\)\s*\|", x.text, re.I)
                                    for x in self.lines[d,p][parent_here[-1].index+1:i])):
                        self._add(d, Anchor(p, i, line.key, f"{parent}({label})",
                                            title.casefold(), False, True))
                    continue
                # An (i) after (h) can be a sibling or the first Roman
                # subpart. Use the physical hierarchy when it is available.
                sibling = f"{parent}({label})"
                smaller = bool(line.height and part_height and line.height < part_height - 0.25)
                roman = re.fullmatch(r"i{1,3}|iv|v|vi{1,3}|ix|x", label)
                if (
                    part
                    and roman
                    and (
                        smaller
                        or (
                            sibling != next_number(part)
                            and (len(label) > 1 or label == "i")
                            and (not part_height or line.height <= part_height + 0.25)
                        )
                    )
                ):
                    target = f"{part}({label})"
                else:
                    part = target = sibling
                    part_height = line.height
                self._add(
                    d, Anchor(p, i, line.key, target, title.strip().casefold(), bool(cont), False)
                )

    def _add(self, d, a):
        self.by_doc[d].append(a)
        self.anchors[d, a.target].append(a)

    def _body_between(self, d, p, first, stop):
        lines = self.lines[d, p]
        for line in lines[first:stop]:
            # Unpositioned table rows are appended before text by the reader.
            # That ordering cannot prove any content *above* a physical heading.
            if stop is not None:
                boundary = lines[stop]
                if line.height and boundary.height:
                    if line.y + line.height > boundary.y:
                        continue
                elif line.table or boundary.table or bool(line.height) != bool(boundary.height):
                    continue
            s = line.text
            if NUMBERED.match(s) and CONTINUED.search(s):
                continue
            if PART.match(s) and heading_title("Part " + PART.match(s)[2]):
                continue
            if re.fullmatch(r"(?:[. …]*)(?:[A-Za-z]-)?\d{1,5}", s):
                continue
            if re.search(r"\d|[.!?]$|\w+\s+\w+\s+\w+", s):
                return True
        return False

    def _uncertain_order(self, d, p, index):
        lines = self.lines[d, p]
        head = lines[index]
        return any(
            (line.table and not (head.height and line.height))
            or (bool(line.height) != bool(head.height))
            or (line.height and head.height and line.y < head.y < line.y + line.height)
            for i, line in enumerate(lines) if i != index
        )

    def named_extent(self, d, page, title, origin):
        """A name locates a start. Only a visible heading hierarchy proves its end."""
        hold = ([page], "section extent not established")
        lines = self.lines[d, page]
        starts = [(i, line) for i, line in enumerate(lines)
                  if line.key != origin and not line.table and line.text.casefold() == title]
        if len(starts) != 1:
            return hold
        start, first = starts[0]
        if not first.height:
            return hold
        # Distinguish display type from ordinary paragraph lines. A merged
        # line or an undifferentiated body font does not prove heading level.
        if not any(line.height and line.height < first.height - 0.25
                   and not line.table and len(line.text.split()) >= 5
                   for line in lines[start + 1:]):
            return hold
        for p in sorted(n for doc, n in self.lines if doc == d and n >= page):
            for i, line in enumerate(self.lines[d, p]):
                if (p, i) <= (page, start) or line.table:
                    continue
                if not line.height:
                    return hold
                if line.height < first.height - 0.25:
                    continue
                if (not physical_title(line.text) or not line.text[0].isupper()
                        or line.text.casefold() == title):
                    return hold
                end = p - 1
                if self._body_between(d, p, start + 1 if p == page else 0, i):
                    end = p
                elif p == page or self._uncertain_order(d, p, i):
                    return hold
                if end - page > len(self.lines):
                    return hold
                return list(range(page, end + 1)), ""
        return hold

    def body(self, d, p, target):
        here = [a for a in self.anchors[d, target] if a.page == p]
        if not here and not self.anchors[d, target] and target.isdigit():
            # A sibling may end on the same page as the first subnote.
            here = [a for a in self.by_doc[d] if a.page == p and child_of(a.target, target)]
        if any(a.inline for a in here):
            return True
        start = here[0].index + 1 if here else 0
        stop = None
        for a in self.by_doc[d]:
            if a.page != p or a.index < start or child_of(a.target, target):
                continue
            if child_of(target, a.target) and a.continued:
                continue
            stop = a.index
            break
        return self._body_between(d, p, start, stop)

    def _different_line(self, d, anchor, origin, span):
        # A single stored paragraph can cover several printed headings.
        # The referencing span must belong to a different physical line.
        if anchor.key != origin:
            return True
        if not span:
            return False
        lines = [(pg, y, h) for pg, y, h, a, b in self.layouts.get(origin, ())
                 if a <= span[0] < span[1] <= b]
        if len(lines) != 1:
            return False
        p, y, h = lines[0]
        head = self.lines[d, anchor.page][anchor.index]
        return p != anchor.page or bool(h and head.height and
                                         (head.y + head.height <= y or y + h <= head.y))

    def _parent_span(self, d, target, origin, span):
        """A bare parent may consist solely of an explicit numbered family."""
        missing = ([], "missing or ambiguous heading")
        if not target.isdigit() or self.anchors[d, target]:
            return missing
        entries = self.by_doc[d]
        family = [(i, a) for i, a in enumerate(entries) if child_of(a.target, target)]
        if not family:
            return missing
        start, first = family[0]
        last = family[-1][0]
        if (last + 1 >= len(entries) or last - start + 1 != len(family)
                or not self._different_line(d, first, origin, span)):
            return missing
        following = entries[last+1]
        if (not forward_boundary(target, following.target) or following.continued
                or (start and not forward_boundary(entries[start-1].target, target))):
            return missing
        # A stray decimal or an incomplete family is not an implied parent.
        for number, (_, a) in enumerate(family, 1):
            head = self.lines[d, a.page][a.index]
            if (a.target != f"{target}.{number}" or a.continued or head.table
                    or not re.match(r"(?i)^note\s+\d+\.\d+\b", head.text)):
                return missing
        if len(family) == 1 and not (
            start and self.lines[d, entries[start-1].page][entries[start-1].index].text.lower().startswith("note ")
            and self.lines[d, following.page][following.index].text.lower().startswith("note ")
        ):
            return missing
        end, reason = self.pages(d, family[-1][1].target, origin, True, span)
        if reason or not end:
            return [], reason or missing[1]
        return list(range(first.page, end[-1]+1)), ""

    def pages(self, d, target, origin, require_extent, span=None):
        items = [a for a in self.anchors[d, target]
                 if a.continued or self._different_line(d, a, origin, span)]
        if not items:
            return self._parent_span(d, target, origin, span)
        starts = [a for a in items if not a.continued]
        if len(starts) != 1:
            return [], "missing or ambiguous heading"
        first = starts[0]
        pages = [first.page]
        for a in items:
            if not a.continued or a.page < first.page:
                continue
            if a.title != first.title or a.page != pages[-1] + 1:
                return pages, "ambiguous or noncontiguous continuation"
            pages.append(a.page)
        # An unheaded page belongs to the note only when a subsequent
        # same-level heading bounds the span. A shared page belongs to both.
        for a in self.by_doc[d]:
            if (a.page, a.index) <= (first.page, first.index) or a.target == target:
                continue
            if child_of(a.target, target) or (child_of(target, a.target) and a.continued):
                continue
            if a.page < pages[-1]:
                return pages, "conflicting note boundaries"
            if not forward_boundary(target, a.target) or a.continued:
                return pages, "uncertain next note heading"
            if a.page == pages[-1]:
                return pages, ""
            end = a.page - 1
            if self._body_between(d, a.page, 0, a.index):
                end = a.page
            elif self._uncertain_order(d, a.page, a.index):
                return list(range(first.page, end + 1)), "unproven order at note boundary"
            return list(range(first.page, end + 1)), ""
        if d in self.ranges and target.isdigit() and pages[-1] <= self.ranges[d][1]:
            return list(range(first.page, self.ranges[d][1] + 1)), ""
        if require_extent and pages[-1] < self.last[d]:
            return pages, "note extent not established"
        return pages, ""
