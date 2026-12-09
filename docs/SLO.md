# SLOs, alerts and burn rates

Files: `observability/prometheus/rules/recording.yml` (SLIs, burn rates), `alerts.yml` (alerts),
`observability/prometheus/rules-tests/alerts_test.yml` (`promtool test rules`), dashboards in
`observability/grafana/dashboards/` (Grafana folder "RAG", container path `/var/lib/grafana/dashboards`,
provider in `observability/grafana/provisioning/dashboards/dashboards.yml`).
Prometheus must load `rule_files: ["/etc/prometheus/rules/*.yml"]` (mount `observability/prometheus/rules`).

## Metric name table (single place to correct)

Prometheus names are derived from the OTel names (dots to underscores, unit suffix, `_total` on counters).
Verify against the collector's `:8889/metrics`, then change only the listed location.

| Purpose | Assumed Prometheus name | Labels used | Where to change |
|---|---|---|---|
| /ask HTTP (old semconv) | `http_server_request_duration_seconds_{count,bucket}` | `service_name`, `http_route="/ask"`, `http_response_status_code` | top of `recording.yml` only (all alerts/dashboards use `rag:ask_*`) |
| /ask HTTP (stable semconv, verified) | `http_server_request_duration_seconds_*` | `http_route`, `http_response_status_code` | 15s bucket added by an OTel View in rag-api |
| Queue depth | `rag_queue_depth` | `service_name` | `alerts.yml`, dashboards constant var `m_queue` |
| Dead-letter depth | `rag_queue_dead_letter_depth` | | `alerts.yml`, var `m_dlq` |
| Docs processed | `rag_documents_processed_total` | `outcome` | `alerts.yml`, var `m_docs` |
| Chunks stored | `rag_chunks_stored_total` | | var `m_chunks` |
| Doc processing / embed batch | `rag_document_processing_duration_seconds_*`, `rag_embed_batch_duration_seconds_*` | | vars `m_proc_dur`, `m_embed_dur` |
| LLM latency | `llm_request_duration_seconds_*` | `llm_provider`, `llm_model`, `llm_operation`, `outcome` | var `m_llm_dur` |
| LLM tokens | `llm_tokens_total` | `llm_provider`, `llm_model`, `llm_operation`, `token_type` | var `m_tokens` |
| LLM cost | `llm_cost_USD_total` (unit `USD` may be kept verbatim, lowercased, or dropped) | `llm_provider`, `llm_model` | var `m_cost` |
| Abstentions | `rag_ask_abstentions_total` | | var `m_abst` |
| Best distance | `rag_retrieval_best_distance_*` | `le` | var `m_dist` |
| Watcher | `rag_watcher_events_emitted_total`, `rag_watcher_poll_duration_seconds_*`, `rag_watcher_poll_errors_total` | | vars `m_w_*` |
| Liveness | `target_info{job=...}`, `up{job=~".*otel-collector.*"}` | | `alerts.yml` |

Dashboard variables `m_*` are hidden constants (Dashboard settings, Variables). Also assumed: the collector
runs the Prometheus exporter with `resource_to_telemetry_conversion` so `service_name` is a label.
Loki log queries assume the label `service_name`; Tempo queries use TraceQL `resource.service.name`.

Important: neither semconv default histogram has a 15s bucket (old: ... 10000 ms max; stable: ... 10 s max).
The latency SLI `rag:ask_slow_ratio:*` needs `le="15.0"` (or `le="15.0"`); the rag-api must configure an
OTel SDK View with explicit bucket boundaries for the HTTP server duration histogram that include 15000 ms.
Until then the SLI reads 100% slow or undefined and the latency burn alerts will not be meaningful.

## SLO definitions

| SLO | SLI | Target | Window | Error budget |
|---|---|---|---|---|
| Availability | `POST /ask` non-5xx / all `POST /ask` | 99% | 30d | 1% of requests (`0.01`) |
| Latency | `POST /ask` completing in under 15s / all (CPU Ollama) | 95% | 30d | 5% of requests (`0.05`) |

Recording rules: `rag:ask_error_ratio:rate<W>`, `rag:ask_slow_ratio:rate<W>` for W in 5m, 30m, 1h, 2h, 6h, 1d, 3d, 30d;
`rag:slo_{availability,latency}_burn:rate<W>` = ratio / budget; `rag:slo_*_budget_remaining:30d` = 1 - burn over 30d
(negative means the budget is overspent). Percentile series: `rag:ask_latency_seconds:p{50,95,99}_5m`.

## Error-budget math

Burn rate 1 spends exactly the budget over 30d. Time to exhaustion = 30d / burn rate.
At 99% availability, 1000 asks/day allow 10 failures/day (300 per 30d). 14.4x burn exhausts the budget in ~2.1 days
and consumes 2% of the budget in 1h; 6x exhausts it in 5 days and consumes 5% in 6h.

## Burn-rate alerts

Multi-window, multi-burn-rate (Google SRE workbook). Both windows must exceed the threshold, the short one makes the alert reset quickly.

| Alert | Severity | Condition | for |
|---|---|---|---|
| `Rag{SloAvailability,SloLatency}FastBurn` | critical | burn(1h) > 14.4 and burn(5m) > 14.4 | 2m |
| `Rag{SloAvailability,SloLatency}SlowBurn` | warning | burn(6h) > 6 and burn(30m) > 6 | 15m |

First steps: open the RAG Overview dashboard (SLO burn row), find the start of the burn, open error traces
(availability) or slow traces (latency) in Tempo, check recent deploys/config changes, check LLM provider
errors on the LLM dashboard, roll back or switch provider/model. Low traffic makes ratios noisy: one failure in a quiet hour can trip the fast burn.

## Alerts

### RagDeadLetterNotEmpty
`max(rag_queue_dead_letter_depth) > 0` for 2m, critical. Events exhausted retries and sit in the dead-letter queue; those documents are not ingested.
First steps: Loki `{service_name="rag-worker"} |= "dead_letter"`; Tempo `{ resource.service.name="rag-worker" && status=error }` for the exception; fix cause (bad file, Ollama down, DB error); replay the DLQ with the project's replay command.

### RagQueueBacklog
`max(rag_queue_depth) > 20` for 5m, warning. Ingest is slower than arrival. Check worker liveness, embed batch duration (Ingestion dashboard), Ollama CPU, then add worker replicas.

### RagAskErrorRateHigh
`rag:ask_error_ratio:rate5m > 0.05` for 5m, critical. Check rag-api logs and error traces, LLM error rate by provider (LLM dashboard), Postgres and Redis health, Ollama reachability.

### RagAskLatencyP95High
`rag:ask_latency_seconds:p95_5m > 15` for 5m, warning. In a slow trace compare `llm.embed`, `rag.retrieve`, `llm.chat` span durations; typical cause is a saturated CPU Ollama or a cold model load. Consider a smaller model or Claude.

### RagProcessingStalled
No increase of `rag_documents_processed_total` for 10m while `rag_queue_depth > 0`, critical. Worker hung, crashed, or blocked on a dependency. `docker compose ps`, worker logs, Redis connectivity, Ollama embeddings; look for a long-running `worker.process_event` span.

### Service down
`RagApiDown`, `RagWorkerDown`, `RagWatcherDown`: `absent_over_time(target_info{job="..."}[2m])`, critical. No telemetry from the service. The collector's Prometheus exporter keeps series for its `metric_expiration` (default 5m), so detection can lag; lower it in the collector config for faster alerts. Check `docker compose ps`, service logs, then `OTEL_EXPORTER_OTLP_ENDPOINT` and collector logs.

### RagCollectorDown
`up{job=~".*otel-collector.*"} == 0` for 2m, critical. Prometheus cannot scrape `otel-collector:8889`; all other metric alerts are blind. Check the container and its exporter config. The Prometheus scrape job name must contain `otel-collector`.

## Testing

```
docker run --rm --entrypoint promtool -v $PWD/observability/prometheus:/p:ro prom/prometheus test rules /p/rules-tests/alerts_test.yml
docker run --rm --entrypoint promtool -v $PWD/observability/prometheus/rules:/r:ro prom/prometheus check rules /r/recording.yml /r/alerts.yml
```
