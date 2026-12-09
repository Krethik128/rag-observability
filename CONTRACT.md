# Observability contract (shared by all branches)

Project: the RAG pipeline from project 1 (copied under `services/`, `db/`) instrumented with OpenTelemetry
and observed with Grafana, Tempo, Loki and Prometheus. Master = the coordinating session; merge order is
decided by master. Branch per task, commit with trailer
`Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Do NOT push (no remote yet). Do not edit files
outside your own area. Never run commands containing the word "eval" (blocked by the sandbox).

## Pipeline
services --OTLP gRPC--> `otel-collector:4317` --> traces: Tempo | metrics: Prometheus | logs: Loki --> Grafana.
Telemetry is on when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (from `.env`), and the app must still run if it is unset
or the collector is down (never crash or block on telemetry).

## Service names (`service.name`)  `rag-api`, `rag-watcher`, `rag-worker`

## Ports (host)  Grafana 3000, Prometheus 9090, Tempo 3200 (query API), Loki 3100, Collector 4317/4318 (OTLP) and 8889 (Prometheus scrape of collector metrics)
Internal hostnames = compose service names: `otel-collector`, `tempo`, `loki`, `prometheus`, `grafana`.

## Files owned by each branch
- `feat/otel-stack`: `docker-compose.yml` (adds the 5 observability services only), `observability/**` (collector, tempo, loki, prometheus base config w/o rules, grafana provisioning of datasources only).
- `feat/instrument-api`: `services/api/**`.
- `feat/instrument-pipeline`: `services/watcher/**`, `services/worker/**`.
- `feat/dashboards-alerts`: `observability/grafana/dashboards/**`, `observability/grafana/provisioning/dashboards/**`, `observability/prometheus/rules/**`, `docs/SLO.md`.
- docs/README, load script and end-to-end verification: master.

## Each Python service
Add `app/telemetry.py` exposing `setup()` (called once at startup, safe no-op if disabled) and helpers. Use the OpenTelemetry
Python SDK + OTLP gRPC exporters (`opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-grpc`, instrumentation packages for FastAPI/httpx/psycopg/redis as relevant). Add the dependencies to that service's `requirements.txt`.
Logs: root logger emits JSON-ish records through an OTLP log handler AND to stdout; every record inside a span carries `trace_id`/`span_id` (Loki derived-field links to Tempo depend on the trace id appearing in the log body or attributes).

## Trace shape (one trace per document ingestion, one per ask)
- Ingest: `POST /documents` (rag-api, SERVER) -> storage upload span. Event JSON gets an extra field `"traceparent"` (W3C) written by the **watcher** when it emits an event (watcher span `watcher.emit_event`, attrs `doc.key`, `doc.etag`); the **worker** extracts it and continues the trace: `worker.process_event` -> `worker.download`, `worker.parse`, `worker.chunk`, `worker.embed` (attrs `embed.batch_size`), `worker.store`. On failure: span status ERROR + exception recorded, and `dead_letter` event. (Watcher cannot know the API's trace: the watcher starts the trace; link it by attr `doc.key`.) Worker must tolerate events without `traceparent`.
- Ask: `POST /ask` (SERVER) -> `rag.retrieve` (attrs `retrieval.top_k`, `retrieval.hits`, `retrieval.best_distance`) -> `llm.embed` ; `llm.chat` (attrs below).
- LLM span attrs (names follow GenAI conventions): `gen_ai.system` (ollama|anthropic), `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.operation.name` (chat|embed).
  Ollama token counts: `prompt_eval_count` / `eval_count` in the response. Claude: `resp.usage.input_tokens/output_tokens`.

## Metrics (OTel instrument names; the collector's Prometheus exporter turns dots into underscores and appends unit/`_total` suffixes. Dashboards must use the names actually exposed on `:8889/metrics` of the collector)
rag-api:
- `llm.request.duration` histogram, unit `s`, attrs `llm.provider` (ollama|claude), `llm.model`, `llm.operation` (chat|embed), `outcome` (ok|error)
- `llm.tokens` counter, unit `{token}`, attrs `llm.provider`, `llm.model`, `llm.operation`, `token.type` (input|output)
- `llm.cost` counter, unit `USD`, attrs `llm.provider`, `llm.model`. Claude: tokens * `CLAUDE_PRICE_*_PER_MTOK`/1e6. Ollama: 0.
- `rag.ask.abstentions` counter (answered "I don't know" because nothing passed the relevance cutoff)
- `rag.retrieval.best_distance` histogram (cosine distance of the top chunk)
- HTTP server duration/active requests come from the FastAPI instrumentation.
rag-worker:
- `rag.documents.processed` counter attrs `outcome` (ready|skipped|failed)
- `rag.document.processing.duration` histogram unit `s`
- `rag.chunks.stored` counter
- `rag.embed.batch.duration` histogram unit `s`
- `rag.queue.depth` observable gauge = LLEN of `EVENT_QUEUE`; `rag.queue.dead_letter.depth` observable gauge = LLEN of `DEAD_QUEUE`. Observable callbacks must be cheap and swallow Redis errors.
rag-watcher:
- `rag.watcher.events.emitted` counter, `rag.watcher.poll.duration` histogram unit `s`, `rag.watcher.poll.errors` counter

## Alert and SLO targets (for feat/dashboards-alerts)
- Alerts: dead-letter depth > 0 for 2m; queue depth > 20 for 5m; ask error rate > 5% over 5m; ask p95 latency above the SLO threshold; no documents processed while queue depth > 0 for 10m; any service not reporting metrics for 2m.
- SLOs: 99% of `/ask` requests succeed (non-5xx) over 30d; 95% of `/ask` requests under 15s (CPU Ollama); include error-budget burn rate recording rules.

## Verification rules
Real runs only: unit tests may mock, but you must also start the real stack pieces you touched (`docker compose up` of what you need) and show real output. Stop everything you started (`docker compose down`) before finishing. Ollama models are large: reuse existing docker volumes where possible; if a model pull is not feasible, say so rather than faking it.
