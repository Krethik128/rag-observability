import json
from unittest.mock import MagicMock

import pytest
from opentelemetry import trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import main, telemetry
from test_process import EVENT, fake_embed, make


@pytest.fixture
def otel():
    exp, reader = InMemorySpanExporter(), InMemoryMetricReader()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exp))
    mp = MeterProvider(metric_readers=[reader])
    telemetry.rebuild(tp, mp)
    yield exp, reader, tp, mp
    telemetry.rebuild()


def points(reader):
    out = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for m in sm.metrics:
                out[m.name] = m.data.data_points
    return out


def parent_header(tp):
    with tp.get_tracer("t").start_as_current_span("watcher.emit_event") as s:
        c = s.get_span_context()
        return f"00-{c.trace_id:032x}-{c.span_id:016x}-01", c


def test_continues_trace_from_traceparent(monkeypatch, otel):
    exp, reader, tp, _ = otel
    calls, storage = make(monkeypatch)
    header, pctx = parent_header(tp)
    exp.clear()
    main.process_event({**EVENT, "traceparent": header}, None, storage, main.Config(), embed_fn=fake_embed)
    spans = {s.name: s for s in exp.get_finished_spans()}
    assert set(spans) == {"worker.process_event", "worker.download", "worker.parse",
                          "worker.chunk", "worker.embed", "worker.store"}
    root = spans["worker.process_event"]
    assert root.context.trace_id == pctx.trace_id and root.parent.span_id == pctx.span_id
    for n in ("download", "parse", "chunk", "embed", "store"):
        assert spans[f"worker.{n}"].parent.span_id == root.context.span_id
    assert spans["worker.embed"].attributes["embed.batch_size"] == len(calls["chunks"])


def test_missing_traceparent_is_tolerated(monkeypatch, otel):
    exp, *_ = otel
    _, storage = make(monkeypatch)
    assert main.process_event(EVENT, None, storage, main.Config(), embed_fn=fake_embed) == "ready"
    root = [s for s in exp.get_finished_spans() if s.name == "worker.process_event"][0]
    assert root.parent is None


def test_metrics_ready_and_skipped(monkeypatch, otel):
    _, reader, *_ = otel
    calls, storage = make(monkeypatch)
    main.process_event(EVENT, None, storage, main.Config(), embed_fn=fake_embed)
    monkeypatch.setattr(main.db, "is_ready", lambda c, k, e: True)
    main.process_event(EVENT, None, storage, main.Config(), embed_fn=fake_embed)
    p = points(reader)
    by = {dp.attributes["outcome"]: dp.value for dp in p["rag.documents.processed"]}
    assert by == {"ready": 1, "skipped": 1}
    assert p["rag.chunks.stored"][0].value == len(calls["chunks"])
    assert sum(dp.count for dp in p["rag.document.processing.duration"]) == 2


def test_failure_error_span_and_dead_letter_keeps_traceparent(monkeypatch, otel):
    exp, reader, tp, _ = otel
    calls, storage = make(monkeypatch)
    header, _ = parent_header(tp)
    exp.clear()

    def boom(*a):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(main, "embed", boom)
    r = MagicMock()
    main.handle_raw(json.dumps({**EVENT, "traceparent": header}), None, storage, r, main.Config())
    spans = {s.name: s for s in exp.get_finished_spans()}
    root = spans["worker.process_event"]
    assert root.status.status_code == trace.StatusCode.ERROR
    assert any(e.name == "exception" for e in root.events)
    assert spans["worker.embed"].status.status_code == trace.StatusCode.ERROR
    assert json.loads(r.lpush.call_args[0][1])["traceparent"] == header
    assert points(reader)["rag.documents.processed"][0].attributes["outcome"] == "failed"


def test_queue_gauges_read_redis_and_swallow_errors(monkeypatch, otel):
    _, reader, _, mp = otel
    lens = {"q": 3, "d": 1}
    fake = MagicMock()
    fake.llen.side_effect = lambda k: lens[k]
    import redis
    monkeypatch.setattr(redis.Redis, "from_url", lambda *a, **k: fake)
    telemetry.register_queue_gauges("redis://x", "q", "d", meter=mp.get_meter("g"))
    p = points(reader)
    assert p["rag.queue.depth"][0].value == 3
    assert p["rag.queue.dead_letter.depth"][0].value == 1
    fake.llen.side_effect = ConnectionError("down")
    data = reader.get_metrics_data()  # must not raise; no observations
    assert data is None or not data.resource_metrics
