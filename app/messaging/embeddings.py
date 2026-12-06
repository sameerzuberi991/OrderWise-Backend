"""Sentence embeddings for product matching (Unaiza). DATA ACCESS layer (a local model).

The only file that loads sentence-transformers. The model, chosen for decision
G10, is downloaded from Hugging Face on first use (about 470 MB) and cached.
"""
import logging
import threading
import time
from functools import lru_cache

log = logging.getLogger("orderwise.messaging")

MODEL_NAME = "intfloat/multilingual-e5-small"
DIMENSION = 384       # must match models.EMBEDDING_DIM and vector(384) in schema.sql
PREFIX = "query: "    # e5 models expect it on both texts of a symmetric comparison

_loading = threading.Lock()


def preload() -> None:
    """Start loading the model now, on its own thread, so the first chat message
    that names a product does not wait for it (about 50 s on a laptop). The API
    calls this at startup; a failure is logged and the model loads on first use."""
    def load():
        try:
            _loaded()
        except Exception:
            log.warning("could not preload %s; it will load on first use", MODEL_NAME, exc_info=True)
    threading.Thread(target=load, name="preload-embeddings", daemon=True).start()


def _loaded():
    with _loading:   # a message that comes in during the preload waits for it instead of loading a second copy
        return get_model()


@lru_cache
def get_model():
    from sentence_transformers import SentenceTransformer  # slow import: only when matching is used
    started = time.perf_counter()
    model = SentenceTransformer(MODEL_NAME, device="cpu")
    size = len(model.encode(["size check"])[0])
    if size != DIMENSION:
        raise RuntimeError(f"{MODEL_NAME} makes {size}-number vectors; the database column holds {DIMENSION}")
    log.info("loaded %s in %.1f s", MODEL_NAME, time.perf_counter() - started)
    return model


def embed(texts: list[str]) -> list[list[float]]:
    """One unit-length vector per text. Texts are compared in lower case."""
    if not texts:
        return []
    vectors = _loaded().encode([PREFIX + text.strip().lower() for text in texts], normalize_embeddings=True)
    return [[float(x) for x in vector] for vector in vectors]
