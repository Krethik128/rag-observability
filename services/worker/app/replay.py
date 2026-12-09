"""Inspect and replay the dead-letter queue.

    docker compose run --rm worker python -m app.replay --list
    docker compose run --rm worker python -m app.replay --replay [--limit N]

Replayed events go back on EVENT_QUEUE (without the `error` field). Events that fail again
land in the dead queue again, so a replay never loops forever.
"""
import argparse
import json
import os
import sys

import redis


def pending(r, dead_queue: str) -> list[dict]:
    out = []
    for raw in r.lrange(dead_queue, 0, -1):
        try:
            out.append(json.loads(raw))
        except ValueError:
            out.append({"raw": raw})
    return out


def replay(r, dead_queue: str, event_queue: str, limit: int | None = None) -> int:
    """Move up to `limit` events (all if None) from the dead queue back to the event queue."""
    moved = 0
    # Take exactly the events present now, so events that fail again aren't picked up in this run.
    budget = r.llen(dead_queue) if limit is None else min(limit, r.llen(dead_queue))
    for _ in range(budget):
        raw = r.rpop(dead_queue)  # oldest first (workers LPUSH new failures to the head)
        if raw is None:
            break
        try:
            event = json.loads(raw)
        except ValueError:
            r.lpush(dead_queue, raw)  # unparseable: keep it, can't be replayed
            continue
        event.pop("error", None)
        r.lpush(event_queue, json.dumps(event))
        moved += 1
    return moved


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="show dead-lettered events")
    g.add_argument("--replay", action="store_true", help="move dead-lettered events back to the main queue")
    ap.add_argument("--limit", type=int, help="max events to replay")
    a = ap.parse_args()

    r = redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://redis:6379/0"),
                             decode_responses=True, socket_timeout=30)
    dead = os.environ.get("DEAD_QUEUE", "doc_events_dead")
    if a.list:
        events = pending(r, dead)
        for e in events:
            print(json.dumps(e))
        print(f"{len(events)} dead-lettered event(s)", file=sys.stderr)
        return 0
    n = replay(r, dead, os.environ.get("EVENT_QUEUE", "doc_events"), a.limit)
    print(f"replayed {n} event(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
