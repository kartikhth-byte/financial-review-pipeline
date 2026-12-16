"""Compare independent OCR with extracted text without forgiving missing numbers."""
import difflib
import re


def ocr_tokens(text):
    # Single digits (including signed/currency/percentage forms) are evidence.
    # Keep alphabetic noise filtering separate from numeric token recognition.
    return [w for w in re.findall(r"[+−-]?[£$€]?[^\W_][\w£$€%.,'-]*", text)
            if any(c.isdigit() for c in w) or sum(c.isalpha() for c in w) >= 2]


def unread_tokens(words, extracted):
    tokens = set(w.lower() for w in ocr_tokens(extracted))
    tokens = {t.strip(".,'") for t in tokens}
    # Formatting commas and a currency/percent marker do not change the numeral.
    def numeric(t):
        t = t.replace('−', '-').replace('£', '').replace('$', '').replace('€', '').strip('%')
        return t.replace(',', '').lstrip('+') if re.fullmatch(r"[+-]?\d[\d,.]*", t) else None
    numbers = {numeric(t) for t in tokens} - {None}
    real = []
    for word in words:
        w = word.lower().strip(".,'")
        n = numeric(w)
        if n is not None:
            if n not in numbers:
                real.append(word)
        elif w.isalpha() and (len(w)>=3 or not w.isascii()) and w not in tokens:
            if not difflib.get_close_matches(w, tokens, n=1, cutoff=0.8):
                real.append(word)
    # One stray alphabetic OCR token can be noise; a missing number cannot.
    if words and len(real) <= 1 and len(real) < 0.1 * len(words) and not any(numeric(w.lower().strip(".,'")) is not None for w in real):
        return []
    return real
