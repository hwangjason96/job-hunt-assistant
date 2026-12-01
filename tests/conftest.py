"""Shared test setup: a throwaway database per test, a fake embedder, and a
hard block on the live network (SPEC section 12)."""
import hashlib
import json
from pathlib import Path

import httpx
import numpy as np
import pytest

FIXTURES = Path(__file__).parent / "fixtures"


class FakeEmbedder:
    """Deterministic bag-of-words vectors: texts sharing words are similar."""
    status, error = "ready", None

    def ensure(self): pass
    def ensure_in_background(self): pass

    def embed(self, texts):
        out = np.zeros((len(texts), 64), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in t.lower().split():
                out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1
            n = np.linalg.norm(out[i])
            if n:
                out[i] /= n
        return out


def _blocked(*a, **k):
    raise AssertionError("A test tried to use the live network.")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("JHA_DATA_DIR", str(tmp_path))
    for name in ("get", "post", "stream", "request"):
        monkeypatch.setattr(httpx, name, _blocked)
    monkeypatch.setenv("JHA_NO_AUTORUN", "1")
    monkeypatch.setenv("JHA_PDF_ENGINE", "html")    # LaTeX has its own tests (test_latex.py)
    # API keys go to an in-memory stand-in, never the real system keychain.
    import keyring
    vault: dict = {}
    monkeypatch.setattr(keyring, "get_password", lambda s, k: vault.get((s, k)))
    monkeypatch.setattr(keyring, "set_password", lambda s, k, v: vault.__setitem__((s, k), v))
    for k in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "BRAVE_API_KEY", "SEARCH_PROVIDER",
              "SERPAPI_KEY", "GITHUB_TOKEN", "BLS_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from app import config, db, discovery, embeddings, fetch
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(fetch, "MIN_INTERVAL", 0)
    fetch._robots.clear()
    fetch._last.clear()
    discovery.STATE.update(running=False, notes=[], found=0, new=0, stopping=False, stopped=False)
    discovery._stop.clear()
    db.init()
    embeddings.set_embedder(FakeEmbedder())
    # /api/quit stops the process a moment after answering; a test must never
    # do that, even after the test that called it has finished.
    from app import main
    main._shutdown = lambda: None
    yield


@pytest.fixture
def web(monkeypatch):
    """Route httpx.get to canned replies by URL prefix; anything else is a 404.
    web.routes maps a URL prefix to (status, body); web.calls lists what was asked."""
    class Web:
        routes: dict = {}
        calls: list = []

        def add(self, prefix, body, status=200):
            self.routes[prefix] = (status, body)

    w = Web()
    w.routes, w.calls = {}, []

    def get(url, headers=None, timeout=None, follow_redirects=None, params=None):
        w.calls.append(url)
        for prefix, (status, body) in w.routes.items():
            if url.startswith(prefix):
                return FakeResponse(status, text=body if isinstance(body, str) else json.dumps(body))
        return FakeResponse(404, text="not found")
    monkeypatch.setattr(httpx, "get", get)
    return w


@pytest.fixture
def fixture_json():
    return lambda name: json.loads((FIXTURES / name).read_text())


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        return self._payload if self._payload is not None else json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=None, response=None)
