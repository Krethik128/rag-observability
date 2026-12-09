import logging
import os
import time

import httpx
from opentelemetry.trace import Status, StatusCode

from . import db, telemetry

log = logging.getLogger("api.retrieval")


def embed(text: str) -> list[float]:
    model = os.environ.get("EMBED_MODEL", "nomic-embed-text")
    start = time.perf_counter()
    with telemetry.tracer().start_as_current_span("llm.embed") as span:
        span.set_attribute("gen_ai.system", "ollama")
        span.set_attribute("gen_ai.request.model", model)
        span.set_attribute("gen_ai.operation.name", "embed")
        try:
            r = httpx.post(
                f"{os.environ.get('OLLAMA_URL', 'http://ollama:11434')}/api/embed",
                json={"model": model, "input": text},
                timeout=60,
            )
            r.raise_for_status()
            body = r.json()
            vec = body["embeddings"][0]
        except Exception as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            telemetry.record_llm("ollama", model, "embed", "error", time.perf_counter() - start)
            raise
        tin = int(body.get("prompt_eval_count") or 0)  # Ollama reports this for embeddings when available
        span.set_attribute("gen_ai.usage.input_tokens", tin)
        telemetry.record_llm("ollama", model, "embed", "ok", time.perf_counter() - start, tin)
        return vec


def max_distance() -> float:
    return float(os.environ.get("RELEVANCE_MAX_DISTANCE", "0.42"))


def retrieve(question: str, top_k: int) -> list[dict]:
    """Top-k chunks by cosine distance from ready documents, dropping chunks beyond the relevance cutoff.

    An empty result means "nothing relevant": the API then answers "I don't know" without calling the LLM.
    """
    with telemetry.tracer().start_as_current_span("rag.retrieve") as span:
        span.set_attribute("retrieval.top_k", top_k)
        try:
            out = _retrieve(question, top_k, span)
        except Exception as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            raise
        span.set_attribute("retrieval.hits", len(out))
        return out


def _retrieve(question: str, top_k: int, span) -> list[dict]:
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
    if rows:
        best = float(rows[0][4])
        span.set_attribute("retrieval.best_distance", best)
        telemetry.I.best_distance.record(best)
    cutoff = max_distance()
    return [
        {"doc_key": r[0], "chunk_idx": r[1], "content": r[2], "page": r[3], "distance": round(r[4], 4)}
        for r in rows
        if r[4] <= cutoff
    ]
