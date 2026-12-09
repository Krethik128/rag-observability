"""OpenTelemetry setup (traces, metrics, logs) for rag-api.

Telemetry is enabled only when OTEL_EXPORTER_OTLP_ENDPOINT is set. Exporters are asynchronous
(batch processors / periodic reader), so an unreachable collector never blocks or crashes requests.
Metric instruments are always usable: without a configured provider they are no-ops.
"""
import logging
import os
import sys

from opentelemetry import metrics, trace

SERVICE_NAME = "rag-api"
_configured = False


class TraceContextFilter(logging.Filter):
    """Adds trace_id/span_id (hex, or '-' outside a span) to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            record.trace_id = format(ctx.trace_id, "032x")
            record.span_id = format(ctx.span_id, "016x")
        else:
            record.trace_id = record.span_id = "-"
        return True


def enabled() -> bool:
    return bool(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip())


def _setup_stdout_logging() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if any(getattr(h, "_rag_stdout", False) for h in root.handlers):
        return
    h = logging.StreamHandler(sys.stdout)
    h._rag_stdout = True
    h.addFilter(TraceContextFilter())
    h.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s trace_id=%(trace_id)s span_id=%(span_id)s %(message)s"))
    root.addHandler(h)


# The latency SLO counts /ask requests under 15s, so the HTTP server duration histograms need a 15s bucket.
HTTP_MS_BUCKETS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 15000, 30000, 60000, 120000]
HTTP_S_BUCKETS = [b / 1000 for b in HTTP_MS_BUCKETS]


def http_duration_views():
    """Views for both the legacy (`http.server.duration`, ms) and stable semconv
    (`http.server.request.duration`, s) FastAPI/ASGI server duration histograms."""
    from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View

    return [
        View(instrument_name="http.server.duration",
             aggregation=ExplicitBucketHistogramAggregation(HTTP_MS_BUCKETS)),
        View(instrument_name="http.server.request.duration",
             aggregation=ExplicitBucketHistogramAggregation(HTTP_S_BUCKETS)),
    ]


def setup() -> bool:
    """Configure telemetry once. Returns True if OTLP export was enabled. Never raises."""
    global _configured
    if _configured:
        return enabled()
    _configured = True
    try:
        _setup_stdout_logging()
    except Exception:  # pragma: no cover
        pass
    if not enabled():
        logging.getLogger("api.telemetry").info("telemetry disabled (OTEL_EXPORTER_OTLP_ENDPOINT unset)")
        return False
    try:
        from opentelemetry._logs import set_logger_provider
        try:
            from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
        except ImportError:
            from opentelemetry.exporter.otlp.proto.grpc.log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        try:  # opentelemetry-sdk >= 1.46 moved/removed these
            from opentelemetry.sdk.logs import LoggerProvider
            from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        except ImportError:
            from opentelemetry.sdk._logs import LoggerProvider
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        try:
            from opentelemetry.instrumentation.logging.handler import LoggingHandler
        except ImportError:
            from opentelemetry.sdk._logs import LoggingHandler
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", SERVICE_NAME)})
        tp = TracerProvider(resource=resource)
        tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
        trace.set_tracer_provider(tp)

        interval = int(os.environ.get("OTEL_METRIC_EXPORT_INTERVAL", "5000"))
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(timeout=5), export_interval_millis=interval, export_timeout_millis=5000)
        mp = MeterProvider(resource=resource, metric_readers=[reader], views=http_duration_views())
        metrics.set_meter_provider(mp)

        lp = LoggerProvider(resource=resource)
        lp.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(timeout=5)))
        set_logger_provider(lp)
        otlp_handler = LoggingHandler(level=logging.INFO, logger_provider=lp)
        otlp_handler.addFilter(TraceContextFilter())
        # never ship the exporters' own error logs through the exporter (feedback loop when collector is down)
        otlp_handler.addFilter(lambda r: not r.name.startswith("opentelemetry"))
        logging.getLogger().addHandler(otlp_handler)

        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

        FastAPIInstrumentor().instrument()  # patches FastAPI: call before the app is created
        HTTPXClientInstrumentor().instrument()
        PsycopgInstrumentor().instrument()
        init_instruments()
        return True
    except Exception:
        logging.getLogger("api.telemetry").exception("telemetry setup failed; continuing without it")
        return False


# ---------------------------------------------------------------- metrics / helpers

_DEFAULT_PRICE_IN = 5.0
_DEFAULT_PRICE_OUT = 25.0


def _price(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def compute_cost(provider: str, input_tokens: int, output_tokens: int) -> float:
    """USD cost. Claude: tokens * CLAUDE_PRICE_*_PER_MTOK / 1e6. Ollama (local): 0."""
    if provider != "claude":
        return 0.0
    return (input_tokens * _price("CLAUDE_PRICE_INPUT_PER_MTOK", _DEFAULT_PRICE_IN)
            + output_tokens * _price("CLAUDE_PRICE_OUTPUT_PER_MTOK", _DEFAULT_PRICE_OUT)) / 1e6


def ollama_tokens(body: dict) -> tuple[int, int]:
    """(input, output) tokens from an Ollama response (prompt_eval_count / eval_count); missing -> 0."""
    def n(k):
        v = body.get(k) if isinstance(body, dict) else None
        return int(v) if isinstance(v, (int, float)) else 0
    return n("prompt_eval_count"), n("eval_count")


def claude_tokens(usage) -> tuple[int, int]:
    """(input, output) tokens from an Anthropic `usage` object; missing -> 0."""
    if usage is None:
        return 0, 0
    return int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0)


class _Instruments:
    pass


I = _Instruments()


def init_instruments(meter_provider=None) -> None:
    """(Re)create the metric instruments; tests pass their own MeterProvider."""
    meter = (meter_provider or metrics.get_meter_provider()).get_meter(SERVICE_NAME)
    I.duration = meter.create_histogram(
        "llm.request.duration", unit="s", description="LLM provider call duration")
    I.tokens = meter.create_counter("llm.tokens", unit="{token}", description="LLM tokens used")
    I.cost = meter.create_counter("llm.cost", unit="USD", description="Estimated LLM cost")
    I.abstentions = meter.create_counter(
        "rag.ask.abstentions", unit="{abstention}", description="Asks answered 'I don't know' (no chunk passed cutoff)")
    I.best_distance = meter.create_histogram(
        "rag.retrieval.best_distance", unit="1", description="Cosine distance of the top retrieved chunk")


def record_llm(provider: str, model: str, operation: str, outcome: str, duration_s: float,
               input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Record duration/tokens/cost metrics for one provider call. Returns the cost."""
    base = {"llm.provider": provider, "llm.model": model, "llm.operation": operation}
    I.duration.record(duration_s, {**base, "outcome": outcome})
    if input_tokens:
        I.tokens.add(input_tokens, {**base, "token.type": "input"})
    if output_tokens:
        I.tokens.add(output_tokens, {**base, "token.type": "output"})
    cost = compute_cost(provider, input_tokens, output_tokens)
    I.cost.add(cost, {"llm.provider": provider, "llm.model": model})
    return cost


def tracer():
    return trace.get_tracer(SERVICE_NAME)


init_instruments()  # proxy instruments: bound to the real provider once set_meter_provider runs
