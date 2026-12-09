import json
from types import SimpleNamespace

from app.main import diff_objects, poll_once


def test_diff_new_changed_unchanged():
    cur = {"a": ("1", 10), "b": ("2", 20), "c": ("3", 30)}
    seen = {"a": "1", "b": "old"}
    assert diff_objects(cur, seen) == [
        {"key": "b", "etag": "2", "size": 20},
        {"key": "c", "etag": "3", "size": 30},
    ]


def test_diff_empty():
    assert diff_objects({}, {"a": "1"}) == []


class FakeMinio:
    def __init__(self, objs):
        self.objs = objs

    def list_objects(self, bucket, recursive=True):
        return [
            SimpleNamespace(object_name=k, etag=e, size=s, is_dir=False)
            for k, (e, s) in self.objs.items()
        ]


class FakeRedis:
    def __init__(self):
        self.h, self.lists = {}, {}

    def hgetall(self, name):
        return dict(self.h)

    def hset(self, name, k, v):
        self.h[k] = v

    def lpush(self, q, v):
        self.lists.setdefault(q, []).insert(0, v)


def test_poll_once_emits_once_and_on_change():
    m, r = FakeMinio({"x.pdf": ('"e1"', 5)}), FakeRedis()
    poll_once(m, r, "documents", "q")
    assert json.loads(r.lists["q"][0]) == {
        "bucket": "documents", "key": "x.pdf", "etag": "e1", "size": 5,
    }
    assert poll_once(m, r, "documents", "q") == []
    m.objs["x.pdf"] = ("e2", 6)
    poll_once(m, r, "documents", "q")
    assert len(r.lists["q"]) == 2 and r.h["x.pdf"] == "e2"
