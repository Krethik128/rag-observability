"""OpenTelemetry setup (traces, metrics, logs over OTLP gRPC).

Enabled only when OTEL_EXPORTER_OTLP_ENDPOINT is set. Otherwise every helper is a no-op
(the OpenTelemetry API falls back to non-recording tracers/meters), so the service runs
unchanged. Exporters batch in background threads, so a dead collector never blocks the app.
"""
import json
import logging
import os
import sys

from opentelemetry import metrics, trace

SERVICE_NAME = "rag-worker"
_enabled = False


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with trace_id/span_id when inside a span."""

    def format(self, record):
        out = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "service": SERVICE_NAME,
            "message": record.getMessage(),
        }
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            out["trace_id"] = format(ctx.trace_id, "032x")
            out["span_id"] = format(ctx.span_id, "016x")
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out)


def _setup_logging(handlers):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(JsonFormatter())
    root.addHandler(stdout)
    for h in handlers:
        root.addHandler(h)


def setup():
    """Configure telemetry once at startup. Never raises. Returns True when OTLP is active."""
    global _enabled
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint or _enabled:
        if not endpoint:
            _setup_logging([])
        return _enabled
    try:
        from opentelemetry._logs import set_logger_provider
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        try:  # OTel SDK >= 1.46 moved logs to opentelemetry.sdk.logs and the handler to the logging instrumentation
            from opentelemetry.instrumentation.logging.handler import LoggingHandler
            from opentelemetry.sdk.logs import LoggerProvider
            from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        except ImportError:
            from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        res = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", SERVICE_NAME)})
        tp = TracerProvider(resource=res)
        tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True, timeout=5)))
        trace.set_tracer_provider(tp)
        interval = int(os.environ.get("OTEL_METRIC_EXPORT_INTERVAL", "10000"))
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=endpoint, insecure=True, timeout=5),
            export_interval_millis=interval, export_timeout_millis=5000)
        mp = MeterProvider(resource=res, metric_readers=[reader])
        metrics.set_meter_provider(mp)
        lp = LoggerProvider(resource=res)
        lp.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint, insecure=True, timeout=5)))
        set_logger_provider(lp)
        _setup_logging([LoggingHandler(level=logging.INFO, logger_provider=lp)])
        _instrument()
        rebuild(tp, mp)
        _enabled = True
        logging.getLogger(SERVICE_NAME).info("telemetry enabled, exporting to %s", endpoint)
    except Exception:  # telemetry must never take the service down
        _setup_logging([])
        logging.getLogger(SERVICE_NAME).exception("telemetry setup failed; continuing without it")
    return _enabled


def _instrument():
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    HTTPXClientInstrumentor().instrument()
    PsycopgInstrumentor().instrument()


class _State:
    def __init__(self, tracer_provider=None, meter_provider=None):
        self.tracer = (tracer_provider or trace).get_tracer("rag-worker")
        m = (meter_provider or metrics).get_meter("rag-worker")
        self.meter = m
        self.processed = m.create_counter("rag.documents.processed", unit="{document}",
                                          description="Documents processed, by outcome")
        self.doc_duration = m.create_histogram("rag.document.processing.duration", unit="s",
                                               description="Time to process one document event")
        self.chunks = m.create_counter("rag.chunks.stored", unit="{chunk}",
                                       description="Chunks written to the database")
        self.embed_duration = m.create_histogram("rag.embed.batch.duration", unit="s",
                                                 description="Duration of one embedding batch call")


state = _State()


def rebuild(tracer_provider=None, meter_provider=None):
    """Rebind tracer and instruments (used by setup() and by tests with in-memory exporters)."""
    global state
    state = _State(tracer_provider, meter_provider)


def register_queue_gauges(redis_url, event_queue, dead_queue, meter=None):
    """Observable gauges for queue depth. Uses its own short-timeout Redis connection so the
    reading is correct while the main loop is blocked in BRPOP. Errors are swallowed."""
    import redis
    from opentelemetry.metrics import Observation

    client = redis.Redis.from_url(redis_url, socket_timeout=2, socket_connect_timeout=2)

    def depth(queue):
        def cb(_options):
            try:
                return [Observation(int(client.llen(queue)))]
            except Exception:
                return []
        return cb

    m = meter or state.meter
    m.create_observable_gauge("rag.queue.depth", callbacks=[depth(event_queue)], unit="{event}",
                              description="Length of the document event queue")
    m.create_observable_gauge("rag.queue.dead_letter.depth", callbacks=[depth(dead_queue)], unit="{event}",
                              description="Length of the dead-letter queue")
