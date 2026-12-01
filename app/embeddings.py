"""Local embeddings through sentence-transformers. The model is not a user
choice (SPEC 4.3): it is fetched once in the background and then runs offline."""
from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np

from . import config

CHUNK_WORDS = 180  # the model reads ~256 tokens, so long text is chunked and averaged


class Embedder:
    def __init__(self):
        self.status = "idle"      # idle | loading | ready | error
        self.error: str | None = None
        self._model = None
        self._lock = threading.Lock()

    def ensure(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            self.status = "loading"
            try:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(config.models()["embedding_model"], device="cpu")
                self.status, self.error = "ready", None
            except Exception as e:  # noqa: BLE001 - shown to the user
                self.status, self.error = "error", str(e)
                raise

    def ensure_in_background(self) -> None:
        if self.status in ("idle", "error"):
            self.status = "loading"
            threading.Thread(target=self._bg, daemon=True).start()

    def _bg(self):
        try:
            self.ensure()
        except Exception:
            pass

    def embed(self, texts: list[str]) -> np.ndarray:
        self.ensure()
        return np.asarray(self._model.encode(texts, normalize_embeddings=True,
                                             show_progress_bar=False), dtype=np.float32)


_embedder = Embedder()


def get() -> Embedder:
    return _embedder


def set_embedder(e) -> None:
    """Tests swap in a fake so nothing is downloaded."""
    global _embedder
    _embedder = e
    embed_short.cache_clear()


@lru_cache(maxsize=4096)
def embed_short(text: str) -> tuple:
    return tuple(float(x) for x in get().embed([text])[0])


def embed_long(text: str) -> np.ndarray:
    words = (text or "").split()
    chunks = [" ".join(words[i:i + CHUNK_WORDS]) for i in range(0, len(words), CHUNK_WORDS)] or [""]
    v = get().embed(chunks).mean(axis=0)
    n = np.linalg.norm(v)
    return (v / n if n else v).astype(np.float32)


def to_blob(v) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def from_blob(b: bytes | None):
    return None if b is None else np.frombuffer(b, dtype=np.float32)
