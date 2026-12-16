"""Embeddings. EMBED_BACKEND=st:<model> uses sentence-transformers (RunPod: BAAI/bge-small-en-v1.5, 384-d).
EMBED_BACKEND=hash is a deterministic hashed bag-of-words fallback for sandboxes that cannot download models."""

import hashlib, math, os, re

BACKEND = os.environ.get("EMBED_BACKEND", "")
_model = None


def dimension():
    global _model
    dim = os.getenv("EMBED_DIM", "384")
    if dim == "auto":
        if not BACKEND.startswith("st:") or not BACKEND[3:].strip():
            raise ValueError(
                "Automatic dimension requires a sentence-transformer model"
            )
        if _model is None:
            from sentence_transformers import SentenceTransformer

            _model = SentenceTransformer(BACKEND[3:])
        dim = _model.get_sentence_embedding_dimension()
    if dim is None or int(dim) < 1:
        raise ValueError("Expected positive embedding dimension")
    return int(dim)


DIM = dimension()


def name():
    if BACKEND != "hash" and not (BACKEND.startswith("st:") and BACKEND[3:].strip()):
        raise ValueError(
            "Set EMBED_BACKEND explicitly to st:<model> or hash for offline tests"
        )
    return BACKEND


def token_windows(model, text):
    """Split the original string, including spaces, and recheck each exact input."""
    limit = int(model.max_seq_length)
    tokenizer = model.tokenizer
    # No implicit prompt may be added after measuring input lengths.
    if getattr(model, "default_prompt_name", None):
        raise ValueError("Set an embedding model without an implicit prompt")
    if not 1 <= limit <= 1000000:
        raise ValueError("Unknown embedding context size")
    stack = [text]
    while stack:
        part = stack.pop()
        size = len(
            tokenizer.encode(
                part, add_special_tokens=True, truncation=False, verbose=False
            )
        )
        if size <= limit:
            yield part, size
            continue
        if len(part) < 2:
            raise ValueError("A single character exceeds the embedding context")
        mid = len(part) // 2
        boundary = part.rfind(" ", max(0, mid // 2), mid)
        cut = boundary + 1 if boundary >= 0 else mid
        stack.extend([part[cut:], part[:cut]])


def _encode_windows(model, texts, coverage):
    # Keep one searchable identity per chunk. No truncated prefix may stand for a source.
    windows, groups = [], []
    for text in texts:
        parts = list(token_windows(model, text))
        groups.append((len(windows), len(parts)))
        windows.extend(piece for piece, _ in parts)
        if coverage is not None:
            coverage.append(
                dict(
                    limit=int(model.max_seq_length),
                    tokens=[size for _, size in parts],
                    characters=[len(piece) for piece, _ in parts],
                )
            )
    if not windows:
        return []
    vectors = model.encode(windows, normalize_embeddings=True, batch_size=64)
    if len(vectors) != len(windows):
        raise ValueError("Missing embedding window")
    out = []
    for start, count in groups:
        group = vectors[start : start + count]
        if count == 1:
            out.append(list(map(float, group[0])))
            continue
        summed = [math.fsum(map(float, column)) for column in zip(*group, strict=True)]
        length = math.sqrt(math.fsum(v * v for v in summed))
        if not math.isfinite(length) or not length:
            raise ValueError("Invalid aggregate embedding")
        out.append([v / length for v in summed])
    return out


def embed(texts, *, coverage=None):
    global _model
    name()
    if BACKEND.startswith("st:"):
        if _model is None:
            from sentence_transformers import SentenceTransformer

            _model = SentenceTransformer(BACKEND[3:])
        return _encode_windows(_model, texts, coverage)
    out = []
    for t in texts:
        v = [0.0] * DIM
        w = re.findall(r"[a-z0-9£%]+", t.lower())
        if coverage is not None:
            coverage.append(dict(limit=None, tokens=[len(w)], characters=[len(t)]))
        for tok in w + [a + "_" + b for a, b in zip(w, w[1:])]:
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            v[h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out
