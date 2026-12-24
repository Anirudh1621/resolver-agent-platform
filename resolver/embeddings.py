"""Optional semantic vectors for hybrid retrieval.

Uses the provider's OpenAI-compatible `/embeddings` endpoint (Gemini's free tier, or a local Ollama model), so no
new dependency or vector database is needed. Off by default (`EMBEDDINGS_ENABLED=true` turns it on).

- Document vectors are cached in SQLite, keyed by item id + content hash + model: each document is embedded once.
- Query vectors are cached in memory.
- Any failure (quota, network, unsupported model) disables semantic ranking for a cool-down period and search
  silently falls back to lexical ranking. Retrieval never breaks a turn.
"""
import hashlib
import json
import math
import threading
import time

import httpx

from resolver import config, db

_override = None          # tests inject a callable: list[str] -> list[list[float]]
_query_cache: dict[tuple[str, str], list[float]] = {}
_cache_lock = threading.Lock()
_disabled_until = 0.0
_last_error: str | None = None
COOLDOWN_S = 300


def set_embedder(fn) -> None:
    """Inject an embedding function (tests). None restores the configured provider."""
    global _override, _disabled_until
    _override, _disabled_until = fn, 0.0
    _query_cache.clear()


def enabled() -> bool:
    s = config.settings
    if _override is not None:
        return True
    return bool(s.embeddings_enabled and s.embedding_model and (s.llm_api_key or s.llm_provider == "ollama"))


def status() -> dict:
    return {"enabled": enabled(), "model": config.settings.embedding_model if enabled() else None,
            "cooling_down": time.monotonic() < _disabled_until, "last_error": _last_error}


def _model_name() -> str:
    return "override" if _override is not None else config.settings.embedding_model


def _embed(texts: list[str]) -> list[list[float]]:
    if _override is not None:
        return _override(texts)
    s = config.settings
    headers = {"Content-Type": "application/json"}
    if s.llm_api_key:
        headers["Authorization"] = f"Bearer {s.llm_api_key}"
    out: list[list[float]] = []
    with httpx.Client(timeout=30) as http:
        for i in range(0, len(texts), 32):
            r = http.post(f"{s.llm_base_url.rstrip('/')}/embeddings", headers=headers,
                          json={"model": s.embedding_model, "input": texts[i:i + 32]})
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
            out.extend(d["embedding"] for d in data)
    return out


def _guard(fn, *args):
    """Run an embedding call; on failure, back off and return None so callers fall back to lexical ranking."""
    global _disabled_until, _last_error
    if time.monotonic() < _disabled_until:
        return None
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - any provider problem means "no semantic signal right now"
        _last_error = f"{type(e).__name__}: {str(e)[:200]}"
        _disabled_until = time.monotonic() + COOLDOWN_S
        db.audit("embeddings.error", {"error": _last_error}, ok=False)
        return None


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def document_vectors(items: list[tuple[str, str]]) -> dict[str, list[float]] | None:
    """items: [(key, text)] -> {key: vector}. Cached per content hash; only new or changed items are embedded."""
    if not enabled() or not items:
        return None
    model = _model_name()
    cached = {r["key"]: r for r in db.q(f"SELECT * FROM embeddings WHERE model=? AND key IN "
                                        f"({','.join('?' * len(items))})", (model, *[k for k, _ in items]))}
    out, missing = {}, []
    for key, text in items:
        row = cached.get(key)
        if row and row["content_hash"] == _hash(text):
            out[key] = json.loads(row["vector"])
        else:
            missing.append((key, text))
    if missing:
        vectors = _guard(_embed, [t[:6000] for _, t in missing])
        if vectors is None:
            return out or None
        for (key, text), vec in zip(missing, vectors):
            db.execute("INSERT OR REPLACE INTO embeddings (key, model, content_hash, vector, created_at) VALUES (?,?,?,?,?)",
                       (key, model, _hash(text), json.dumps(vec), db.now()))
            out[key] = vec
    return out


def query_vector(text: str) -> list[float] | None:
    if not enabled():
        return None
    key = (_model_name(), text)
    with _cache_lock:
        if key in _query_cache:
            return _query_cache[key]
    result = _guard(_embed, [text[:2000]])
    if not result:
        return None
    with _cache_lock:
        if len(_query_cache) > 256:
            _query_cache.clear()
        _query_cache[key] = result[0]
    return result[0]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
