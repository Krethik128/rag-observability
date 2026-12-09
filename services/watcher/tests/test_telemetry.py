import json

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import pytest

from app import telemetry
from app.main import poll_once, timed_poll
from test_main import FakeMinio, FakeRedis


@pytest.fixture
def otel():
    exp, reader = InMemorySpanExporter(), InMemoryMetricReader()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exp))
    telemetry.rebuild(tp, MeterProvider(metric_readers=[reader]))
    yield exp, reader
    telemetry.rebuild()


def metric_points(reader):
    out = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for m in sm.metrics:
                out[m.name] = m.data.data_points
    return out


def test_traceparent_injected_and_span_matches(otel):
    exp, reader = otel
    r = FakeRedis()
    poll_once(FakeMinio({"x.md": ("e1", 5)}), r, "documents", "q")
    ev = json.loads(r.lists["q"][0])
    span = exp.get_finished_spans()[0]
    assert span.name == "watcher.emit_event"
    assert span.attributes["doc.key"] == "x.md" and span.attributes["doc.etag"] == "e1"
    _, trace_id, span_id, _ = ev["traceparent"].split("-")
    assert trace_id == format(span.context.trace_id, "032x")
    assert span_id == format(span.context.span_id, "016x")
    assert metric_points(reader)["rag.watcher.events.emitted"][0].value == 1


def test_poll_metrics_and_errors(otel):
    exp, reader = otel

    class Broken:
        def list_objects(self, *a, **k):
            raise RuntimeError("down")

    assert timed_poll(Broken(), FakeRedis(), "b", "q") == []
    pts = metric_points(reader)
    assert pts["rag.watcher.poll.errors"][0].value == 1
    assert pts["rag.watcher.poll.duration"][0].count == 1
