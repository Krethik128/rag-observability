import json
from unittest.mock import MagicMock

from app import db, main


class FakeResp:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def close(self):
        pass

    def release_conn(self):
        pass


def make(monkeypatch, ready=False, data=b"hello world " * 100):
    calls = {}
    monkeypatch.setattr(db, "is_ready", lambda c, k, e: ready)
    monkeypatch.setattr(db, "set_processing", lambda c, k, e: calls.setdefault("processing", (k, e)))
    monkeypatch.setattr(db, "set_failed", lambda c, k, e: calls.setdefault("failed", (k, e)))
    monkeypatch.setattr(db, "replace_chunks", lambda c, k, ch, em: calls.update(chunks=ch, embs=em))
    storage = MagicMock()
    storage.get_object.return_value = FakeResp(data)
    return calls, storage


EVENT = {"bucket": "documents", "key": "a.txt", "etag": "e1", "size": 1}


def fake_embed(texts, url, model):
    return [[0.0] * 768 for _ in texts]


def test_process_ok(monkeypatch):
    calls, storage = make(monkeypatch)
    assert main.process_event(EVENT, None, storage, main.Config(), embed_fn=fake_embed) == "ready"
    assert calls["processing"] == ("a.txt", "e1")
    assert len(calls["chunks"]) == len(calls["embs"]) > 1
    assert "failed" not in calls


def test_process_idempotent(monkeypatch):
    calls, storage = make(monkeypatch, ready=True)
    assert main.process_event(EVENT, None, storage, main.Config(), embed_fn=fake_embed) == "skipped"
    storage.get_object.assert_not_called()
    assert "processing" not in calls


def test_failure_goes_to_dead_queue(monkeypatch):
    calls, storage = make(monkeypatch)

    def boom(*a):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(main, "embed", boom)
    r = MagicMock()
    main.handle_raw(json.dumps(EVENT), None, storage, r, main.Config())
    assert calls["failed"] == ("a.txt", "e1")
    q, payload = r.lpush.call_args[0]
    assert q == "doc_events_dead"
    assert json.loads(payload)["error"] == "ollama down"


def test_bad_json_dead_lettered():
    r = MagicMock()
    main.handle_raw("not json", None, MagicMock(), r, main.Config())
    assert "error" in json.loads(r.lpush.call_args[0][1])
