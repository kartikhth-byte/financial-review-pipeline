"""Embeddings. EMBED_BACKEND=st:<model> uses sentence-transformers (RunPod: BAAI/bge-small-en-v1.5, 384-d).
EMBED_BACKEND=hash is a deterministic hashed bag-of-words fallback for sandboxes that cannot download models."""
import hashlib, math, os, re
BACKEND = os.environ.get("EMBED_BACKEND", "hash"); DIM = int(os.environ.get("EMBED_DIM", "384"))
_model = None
def name(): return BACKEND
def embed(texts):
    global _model
    if BACKEND.startswith("st:"):
        if _model is None:
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(BACKEND[3:])
        return [list(map(float, v)) for v in _model.encode(list(texts), normalize_embeddings=True, batch_size=64)]
    out = []
    for t in texts:
        v = [0.0] * DIM; w = re.findall(r"[a-z0-9£%]+", t.lower())
        for tok in w + [a + "_" + b for a, b in zip(w, w[1:])]:
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16); v[h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0; out.append([x / n for x in v])
    return out
