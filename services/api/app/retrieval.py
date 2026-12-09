import logging
import os

import httpx

from . import db

log = logging.getLogger("api.retrieval")


def embed(text: str) -> list[float]:
    r = httpx.post(
        f"{os.environ.get('OLLAMA_URL', 'http://ollama:11434')}/api/embed",
        json={"model": os.environ.get("EMBED_MODEL", "nomic-embed-text"), "input": text},
        timeout=60,
    )
    r.raise_for_status()
    return r.json()["embeddings"][0]


def max_distance() -> float:
    return float(os.environ.get("RELEVANCE_MAX_DISTANCE", "0.42"))


def retrieve(question: str, top_k: int) -> list[dict]:
    """Top-k chunks by cosine distance from ready documents, dropping chunks beyond the relevance cutoff.

    An empty result means "nothing relevant": the API then answers "I don't know" without calling the LLM.
    """
    vec = embed(question)
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT c.doc_key, c.chunk_idx, c.content, c.page, c.embedding <=> %s::vector AS dist
               FROM chunks c JOIN documents d ON d.doc_key = c.doc_key
               WHERE d.status = 'ready'
               ORDER BY dist
               LIMIT %s""",
            (vec, top_k),
        ).fetchall()
    log.info("retrieval distances: %s", [round(r[4], 3) for r in rows])
    cutoff = max_distance()
    return [
        {"doc_key": r[0], "chunk_idx": r[1], "content": r[2], "page": r[3], "distance": round(r[4], 4)}
        for r in rows
        if r[4] <= cutoff
    ]
