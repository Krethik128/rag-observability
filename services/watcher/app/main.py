"""Poll MinIO and push new/changed objects to a Redis list."""
import json
import logging
import os
import time

import redis
from minio import Minio
from opentelemetry import propagate

from . import telemetry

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
        # Each emitted event starts its own trace; the worker continues it via "traceparent".
        with telemetry.state.tracer.start_as_current_span("watcher.emit_event") as span:
            span.set_attribute("doc.key", ev["key"])
            span.set_attribute("doc.etag", ev["etag"])
            carrier = {}
            propagate.inject(carrier)
            if "traceparent" in carrier:
                ev["traceparent"] = carrier["traceparent"]
            r.lpush(queue, json.dumps(ev))
            r.hset(SEEN_HASH, ev["key"], ev["etag"])
            telemetry.state.emitted.add(1)
            log.info("emitted %s", ev["key"])
    return events


def timed_poll(client, r, bucket, queue):
    """poll_once plus poll duration / error metrics. Errors are counted and logged, not raised."""
    t0 = time.monotonic()
    try:
        return poll_once(client, r, bucket, queue)
    except Exception as e:
        telemetry.state.poll_errors.add(1)
        log.warning("poll failed: %s", e)
        return []
    finally:
        telemetry.state.poll_duration.record(time.monotonic() - t0)


def main():
    telemetry.setup()  # also configures the root logger (JSON to stdout)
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
        timed_poll(client, r, bucket, queue)
        time.sleep(interval)


if __name__ == "__main__":
    main()
