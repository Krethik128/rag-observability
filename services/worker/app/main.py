import json
import logging
import os
import time

import redis
from minio import Minio

from . import db
from .chunking import chunk_pages
from .embeddings import embed
from .parsing import extract_pages

log = logging.getLogger("worker")


class Config:
    def __init__(self):
        e = os.environ
        self.minio_endpoint = e.get("MINIO_ENDPOINT", "minio:9000")
        self.minio_access = e.get("MINIO_ACCESS_KEY", "minioadmin")
        self.minio_secret = e.get("MINIO_SECRET_KEY", "minioadmin")
        self.redis_url = e.get("REDIS_URL", "redis://redis:6379/0")
        self.event_queue = e.get("EVENT_QUEUE", "doc_events")
        self.dead_queue = e.get("DEAD_QUEUE", "doc_events_dead")
        self.database_url = e.get("DATABASE_URL", "postgresql://postgres:postgres@postgres:5432/docs")
        self.ollama_url = e.get("OLLAMA_URL", "http://ollama:11434")
        self.embed_model = e.get("EMBED_MODEL", "nomic-embed-text")
        self.chunk_size = int(e.get("CHUNK_SIZE", "800"))
        self.chunk_overlap = int(e.get("CHUNK_OVERLAP", "100"))


def download(storage, bucket: str, key: str) -> bytes:
    resp = storage.get_object(bucket, key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


def process_event(event: dict, conn, storage, cfg: Config, embed_fn=None) -> str:
    """Process one event. Returns 'skipped' or 'ready'. Raises on failure (after marking failed)."""
    embed_fn = embed_fn or embed
    key, etag, bucket = event["key"], str(event["etag"]), event["bucket"]
    if db.is_ready(conn, key, etag):
        log.info("skip %s (already ready)", key)
        return "skipped"
    db.set_processing(conn, key, etag)
    try:
        data = download(storage, bucket, key)
        pages = extract_pages(key, data)
        chunks = chunk_pages(pages, cfg.chunk_size, cfg.chunk_overlap)
        embs = embed_fn([c for c, _ in chunks], cfg.ollama_url, cfg.embed_model) if chunks else []
        db.replace_chunks(conn, key, chunks, embs)
    except Exception:
        db.set_failed(conn, key, etag)
        raise
    log.info("ready %s (%d chunks)", key, len(chunks))
    return "ready"


def handle_raw(raw: str, conn, storage, r, cfg: Config) -> None:
    event = None
    try:
        event = json.loads(raw)
        process_event(event, conn, storage, cfg)
    except Exception as exc:
        log.exception("failed processing %s", raw)
        dead = dict(event) if isinstance(event, dict) else {"raw": raw}
        dead["error"] = str(exc)
        r.lpush(cfg.dead_queue, json.dumps(dead))


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    cfg = Config()
    # redis-py >= 8 defaults to a 5s socket timeout, which races with BRPOP(timeout=5) and
    # can drop a popped event. Keep the socket timeout well above the BRPOP wait.
    r = redis.Redis.from_url(cfg.redis_url, decode_responses=True, socket_timeout=30)
    storage = Minio(cfg.minio_endpoint, cfg.minio_access, cfg.minio_secret, secure=False)
    conn = None
    while True:
        try:
            item = r.brpop(cfg.event_queue, timeout=5)
            if item is None:
                continue
            if conn is None or conn.closed:
                conn = db.connect(cfg.database_url)
            handle_raw(item[1], conn, storage, r, cfg)
        except Exception:
            log.exception("loop error; retrying")
            conn = None
            time.sleep(2)


if __name__ == "__main__":
    main()
