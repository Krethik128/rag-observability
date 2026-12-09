"""Poll MinIO and push new/changed objects to a Redis list."""
import json
import logging
import os
import time

import redis
from minio import Minio

SEEN_HASH = "watcher_seen"
log = logging.getLogger("watcher")


def _s(v):
    return v.decode() if isinstance(v, bytes) else v


def diff_objects(current, seen):
    """current: {key: (etag, size)}, seen: {key: etag}. Return events for new/changed keys."""
    return [
        {"key": key, "etag": etag, "size": size}
        for key, (etag, size) in sorted(current.items())
        if seen.get(key) != etag
    ]


def list_current(client, bucket):
    return {
        o.object_name: ((o.etag or "").strip('"'), o.size)
        for o in client.list_objects(bucket, recursive=True)
        if not o.is_dir
    }


def poll_once(client, r, bucket, queue):
    current = list_current(client, bucket)
    seen = {_s(k): _s(v) for k, v in r.hgetall(SEEN_HASH).items()}
    events = diff_objects(current, seen)
    for ev in events:
        ev["bucket"] = bucket
        r.lpush(queue, json.dumps(ev))
        r.hset(SEEN_HASH, ev["key"], ev["etag"])
        log.info("emitted %s", ev["key"])
    return events


def main():
    logging.basicConfig(level=logging.INFO)
    bucket = os.environ.get("MINIO_BUCKET", "documents")
    queue = os.environ.get("EVENT_QUEUE", "doc_events")
    interval = float(os.environ.get("WATCH_INTERVAL_SECONDS", "5"))
    client = Minio(
        os.environ.get("MINIO_ENDPOINT", "minio:9000"),
        access_key=os.environ.get("MINIO_ACCESS_KEY", "minioadmin"),
        secret_key=os.environ.get("MINIO_SECRET_KEY", "minioadmin"),
        secure=False,
    )
    r = redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://redis:6379/0"))
    while True:  # minio may not be up yet; retry
        try:
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
            break
        except Exception as e:
            log.warning("waiting for minio: %s", e)
            time.sleep(interval)
    while True:
        try:
            poll_once(client, r, bucket, queue)
        except Exception as e:
            log.warning("poll failed: %s", e)
        time.sleep(interval)


if __name__ == "__main__":
    main()
