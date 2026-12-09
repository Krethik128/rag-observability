from types import SimpleNamespace

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from app import telemetry


def test_cost_claude(monkeypatch):
    monkeypatch.setenv("CLAUDE_PRICE_INPUT_PER_MTOK", "5")
    monkeypatch.setenv("CLAUDE_PRICE_OUTPUT_PER_MTOK", "25")
    assert telemetry.compute_cost("claude", 1_000_000, 100_000) == pytest.approx(7.5)


def test_cost_ollama_free():
    assert telemetry.compute_cost("ollama", 10**6, 10**6) == 0.0


def test_cost_bad_price_falls_back(monkeypatch):
    monkeypatch.setenv("CLAUDE_PRICE_INPUT_PER_MTOK", "abc")
    assert telemetry.compute_cost("claude", 1_000_000, 0) == pytest.approx(5.0)


def test_ollama_tokens():
    assert telemetry.ollama_tokens({"prompt_eval_count": 12, "eval_count": 7}) == (12, 7)
    assert telemetry.ollama_tokens({}) == (0, 0)
    assert telemetry.ollama_tokens({"eval_count": None}) == (0, 0)


def test_claude_tokens():
    assert telemetry.claude_tokens(SimpleNamespace(input_tokens=3, output_tokens=4)) == (3, 4)
    assert telemetry.claude_tokens(None) == (0, 0)


def test_record_llm_metrics(monkeypatch):
    monkeypatch.setenv("CLAUDE_PRICE_INPUT_PER_MTOK", "5")
    monkeypatch.setenv("CLAUDE_PRICE_OUTPUT_PER_MTOK", "25")
    reader = InMemoryMetricReader()
    telemetry.init_instruments(MeterProvider(metric_readers=[reader]))
    try:
        telemetry.record_llm("claude", "m", "chat", "ok", 1.5, 1000, 200)
        telemetry.record_llm("ollama", "l", "chat", "error", 0.2)
        data = reader.get_metrics_data()
        got = {m.name: m for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
        assert {"llm.request.duration", "llm.tokens", "llm.cost"} <= set(got)
        toks = {(p.attributes["token.type"]): p.value for p in got["llm.tokens"].data.data_points}
        assert toks == {"input": 1000, "output": 200}
        cost = [p for p in got["llm.cost"].data.data_points if p.attributes["llm.provider"] == "claude"][0]
        assert cost.value == pytest.approx(0.01)
        outcomes = {p.attributes["outcome"] for p in got["llm.request.duration"].data.data_points}
        assert outcomes == {"ok", "error"}
    finally:
        telemetry.init_instruments()


def test_setup_disabled_is_noop(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert telemetry.enabled() is False


def test_http_duration_views_have_15s_bucket():
    reader = InMemoryMetricReader()
    mp = MeterProvider(metric_readers=[reader], views=telemetry.http_duration_views())
    mp.get_meter("t").create_histogram("http.server.duration", unit="ms").record(12000)
    mp.get_meter("t").create_histogram("http.server.request.duration", unit="s").record(12)
    got = {m.name: m for rm in reader.get_metrics_data().resource_metrics
           for sm in rm.scope_metrics for m in sm.metrics}
    assert 15000 in got["http.server.duration"].data.data_points[0].explicit_bounds
    assert 15 in got["http.server.request.duration"].data.data_points[0].explicit_bounds
