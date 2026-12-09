import time

import httpx

from . import telemetry


def embed(texts: list[str], url: str, model: str, retries: int = 4, backoff: float = 1.0,
          batch_size: int = 32) -> list[list[float]]:
    """Embed texts via Ollama /api/embed in batches, retrying with exponential backoff."""
    out: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        t0 = time.monotonic()
        for attempt in range(retries):
            try:
                r = httpx.post(f"{url}/api/embed", json={"model": model, "input": batch}, timeout=120)
                r.raise_for_status()
                embs = r.json()["embeddings"]
                if len(embs) != len(batch):
                    raise ValueError("embedding count mismatch")
                out.extend(embs)
                telemetry.state.embed_duration.record(time.monotonic() - t0)
                break
            except (httpx.HTTPError, KeyError, ValueError):
                if attempt == retries - 1:
                    telemetry.state.embed_duration.record(time.monotonic() - t0)
                    raise
                time.sleep(backoff * 2 ** attempt)
    return out
