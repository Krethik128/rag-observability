# RAG Observability: OpenTelemetry + Grafana stack for a RAG pipeline

A document-question-answering pipeline (upload to S3, watcher, Redis queue, worker, pgvector, FastAPI `/ask`
with Ollama or Claude) instrumented end to end with **OpenTelemetry**, observed through **Grafana, Tempo,
Loki and Prometheus**. One trace follows a document from upload to searchable chunks, and every LLM call is
measured for latency, tokens and cost.

The RAG services come from project 1 (`Krethik128/Unnamed`). This repo adds the telemetry layer.

## Contents
[Architecture](#architecture) · [Trace flow](#trace-flow) · [Quick start](#quick-start) · [What you can see](#what-you-can-see) ·
[Signals reference](#signals-reference) · [Alerts and SLOs](#alerts-and-slos) · [Design decisions](#design-decisions) ·
[Layout](#layout) · [Testing](#testing) · [Known limitations](#known-limitations)

## Architecture

```mermaid
flowchart LR
    subgraph App["Application (instrumented with OpenTelemetry SDK)"]
        API["rag-api<br/>FastAPI"]
        WAT["rag-watcher"]
        WRK["rag-worker"]
    end
    subgraph Data["Data services"]
        S3[("SeaweedFS<br/>S3")]
        RED[("Redis<br/>queue + DLQ")]
        PG[("Postgres<br/>+ pgvector")]
        OLL["Ollama / Claude"]
    end
    COL["OpenTelemetry Collector<br/>OTLP :4317 / :4318"]
    subgraph Backends["Telemetry backends"]
        TEM[("Tempo<br/>traces")]
        LOK[("Loki<br/>logs")]
        PRO[("Prometheus<br/>metrics + alert rules")]
    end
    GRA["Grafana<br/>dashboards, Explore"]

    API --> S3 & PG & OLL
    WAT --> S3
    WAT --> RED
    WRK --> RED & S3 & PG & OLL
    API -- "OTLP" --> COL
    WAT -- "OTLP" --> COL
    WRK -- "OTLP" --> COL
    COL -- "traces" --> TEM
    COL -- "logs" --> LOK
    COL -- "metrics :8889" --> PRO
    TEM & LOK & PRO --> GRA
```

| Layer | Technology |
|---|---|
| Instrumentation | OpenTelemetry Python SDK, FastAPI / httpx / psycopg auto-instrumentation, manual spans and metrics |
| Transport | OTLP over gRPC to an OpenTelemetry Collector (contrib) |
| Traces / Logs / Metrics | Tempo / Loki / Prometheus |
| Visualisation | Grafana with provisioned datasources and dashboards |
| App | FastAPI, Redis, Postgres + pgvector, SeaweedFS, Ollama (default) or Claude API |

## Trace flow

One trace per document ingestion. The watcher cannot see the API's trace, so it starts one and writes the W3C
`traceparent` into the Redis event; the worker continues it. Telemetry never blocks the app: with the collector
down or `OTEL_EXPORTER_OTLP_ENDPOINT` unset everything still works.

```mermaid
sequenceDiagram
    autonumber
    participant W as rag-watcher
    participant R as Redis
    participant K as rag-worker
    participant O as Ollama
    participant P as Postgres
    participant C as Collector
    W->>W: span watcher.emit_event (doc.key, doc.etag)
    W->>R: LPUSH event + traceparent
    K->>R: BRPOP event
    K->>K: span worker.process_event (child of the watcher span)
    K->>K: spans download, parse, chunk
    K->>O: span worker.embed, then HTTP POST /api/embed
    K->>P: span worker.store (DELETE / INSERT / UPDATE)
    alt failure
        K--)R: dead-letter event keeps traceparent, span status ERROR
    end
    W--)C: OTLP spans, metrics, logs
    K--)C: OTLP spans, metrics, logs
```

An `/ask` request is its own trace: `POST /ask` → `rag.retrieve` (top_k, hits, best_distance) → `llm.embed`, then
`llm.chat` with `gen_ai.*` attributes (provider, model, input/output tokens).

## Quick start

Requirements: Docker with Compose, about 3 GB for the Ollama models, 8 GB+ RAM.

```bash
cp .env.example .env
docker compose up -d --build        # first run pulls images and models
scripts/traffic.sh 3                # real traffic: uploads samples/, asks answerable + unanswerable questions
```

| UI / endpoint | URL |
|---|---|
| Grafana (admin / admin, anonymous viewer on) | http://localhost:3000, folder **RAG** |
| Prometheus (rules, alerts) | http://localhost:9090 |
| API docs | http://localhost:8000/docs |

Stop with `docker compose down` (`-v` also deletes stored data).
To use Claude for answers, set `ANTHROPIC_API_KEY` in `.env` and send `"provider": "claude"` to `/ask`.

## What you can see

- **RAG Overview**: request rate, error rate, p50/p95/p99 `/ask` latency, queue depth, dead-letter depth, documents processed by outcome.
- **RAG LLM**: tokens/s and cost by provider and model, LLM latency by provider and operation, abstention rate, best-distance distribution.
- **RAG Ingestion Pipeline**: watcher events, worker processing and embed-batch durations, chunks stored, failures.
- Each dashboard has Tempo trace-search and Loki log panels. In Explore, a log line with a `trace_id` links to its trace.

## Signals reference

| Signal | Name (Prometheus form) | Notes |
|---|---|---|
| LLM latency | `llm_request_duration_seconds` | labels provider, model, operation (chat/embed), outcome |
| LLM tokens | `llm_tokens_total` | `token_type` input/output |
| LLM cost | `llm_cost_USD_total` | Claude priced from `CLAUDE_PRICE_*_PER_MTOK`; Ollama is 0 |
| Retrieval | `rag_retrieval_best_distance`, `rag_ask_abstentions_total` | |
| Ingestion | `rag_documents_processed_total{outcome}`, `rag_document_processing_duration_seconds`, `rag_embed_batch_duration_seconds`, `rag_chunks_stored_total` | |
| Queues | `rag_queue_depth`, `rag_queue_dead_letter_depth` | gauges read from Redis |
| Watcher | `rag_watcher_events_emitted_total`, `rag_watcher_poll_duration_seconds`, `rag_watcher_poll_errors_total` | |
| HTTP | `http_server_request_duration_seconds` | 15 s bucket added by an OTel View for the latency SLO |

The full contract (names, attributes, span shapes) is in [CONTRACT.md](CONTRACT.md).

## Alerts and SLOs

Rules live in `observability/prometheus/rules/`, are unit-tested with `promtool`, and explained in [docs/SLO.md](docs/SLO.md).
Alerts: dead-letter not empty, queue backlog, ask error rate, ask p95 latency, processing stalled, service down
(api/worker/watcher/collector), plus fast and slow burn-rate alerts for two SLOs: 99% of `/ask` succeed (30 d) and
95% of `/ask` finish under 15 s.

## Design decisions

| Decision | Why | Cost |
|---|---|---|
| Collector between apps and backends | Apps speak only OTLP; backends can change without code changes | One more container |
| Separate Tempo, Loki, Prometheus | Shows how the pieces connect, closest to production | Five extra containers |
| Trace context inside the Redis event | One trace across an async queue | Event payload carries an extra field |
| Redis not auto-instrumented | `BRPOP` would create a noisy span per poll | Redis calls are not individual spans |
| Rules written against `rag:*` recording rules | Name changes touch one file | Extra rule layer |
| Telemetry optional and non-blocking | The app must not depend on its monitoring | Export failures only appear as log lines |

## Layout

```
docker-compose.yml          app services + telemetry stack
services/{api,watcher,worker}/app/telemetry.py   per-service OTel setup
observability/              collector, tempo, loki, prometheus (+rules, rule tests), grafana (datasources, dashboards)
docs/SLO.md                 SLOs, burn rates, alert runbooks
scripts/traffic.sh          real-traffic generator;  samples/  sample documents
CONTRACT.md                 telemetry contract shared by all branches
```

## Testing

```bash
for d in services/api services/worker services/watcher; do (cd $d && python -m pytest -q); done
docker run --rm -v "$PWD/observability/prometheus:/p" --entrypoint promtool prom/prometheus:v3.16.0 test rules /p/rules-tests/alerts_test.yml
```

Unit tests use in-memory exporters. The pipeline was also run for real: full stack with real Ollama, real traffic,
Prometheus/Tempo/Loki queried for the resulting data, collector-down and endpoint-unset behaviour checked.
Running it exposed name mismatches the contract-based dashboard rules had (stable HTTP metric names, `le="15.0"`,
`target_info` labels); all fixed.

## Known limitations

- The Claude path is only unit-tested for tokens/cost (no API key was available). Run it once with a key.
- Dashboard queries were checked against live Prometheus data; the rendered Grafana panels and the click-through
  from a log line to its trace were not checked visually.
- The Mermaid diagrams were not rendered locally; check them on GitHub.
- OpenTelemetry package versions use lower bounds (`>=`); pin them for reproducible builds.
- Grafana runs with admin/admin and anonymous viewer access: local development only.
