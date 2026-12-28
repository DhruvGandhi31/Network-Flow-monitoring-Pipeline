# Observability — Prometheus + Grafana

## Metrics exposed (`collector/metrics.py`, served at `:9100/metrics`)

See `components.md` for the full table. Prometheus scrapes this endpoint
every 5 seconds (`deploy/prometheus/prometheus.yml`, single job
`netflow-collector`, target `collector:9100` — the Docker Compose service
name, resolved via Compose's embedded DNS).

When archival is enabled the collector also exports
`netflow_archive_objects_written_total`, `netflow_archive_records_written_total`,
`netflow_archive_write_failures_total` and `netflow_archive_records_dropped_total`
(unlabelled counters). A non-zero failures or dropped
counter is the signal that archival is unhealthy.

`prometheus_client` also auto-exports standard process/GC metrics
(`python_gc_objects_collected_total`, `python_info`, etc.) alongside the
`netflow_*` metrics — visible on `/metrics` but not surfaced on the
dashboard.

## Grafana provisioning

Grafana auto-configures itself from files mounted read-only into the
container — no manual UI setup required after `docker compose up`:

- `deploy/grafana/provisioning/datasources/datasource.yml` registers
  Prometheus (`http://prometheus:9090`) as the default datasource.
- `deploy/grafana/provisioning/dashboards/dashboard.yml` tells Grafana to
  load any dashboard JSON found in `/var/lib/grafana/dashboards` (mounted
  from `deploy/grafana/dashboards/`).
- `deploy/grafana/dashboards/flow_overview.json` is that dashboard —
  UID `netflow-sentry-overview`, 5s auto-refresh, last-15-minutes default
  window.

Anonymous viewer access is enabled in `docker-compose.yml`
(`GF_AUTH_ANONYMOUS_ENABLED=true`, role `Viewer`) so the dashboard is
viewable at `http://localhost:3000` with no login; `admin`/`admin` is set for
editing.

The datasource sets `timeInterval: 5s` to match the scrape interval. Without it
Grafana assumes 15s and steps over short spikes.

## Dashboard panels (`flow_overview.json`)

The *Agent* menu at the top filters every panel except active agents and archive
failures.

| Panel | PromQL (without the agent filter) |
|---|---|
| Active agents | `netflow_active_agents` |
| Records in latest batches | `sum(netflow_last_batch_size)` |
| Anomalies, last hour | `sum(increase(netflow_anomalies_total[1h]))` |
| Archive failures and drops, last hour | `increase(...[1h])` of the write-failure and dropped-record counters, added |
| Records per second by protocol | `sum by (protocol) (rate(netflow_flows_received_total[1m]))` |
| Records per second by connection status | `sum by (status) (rate(netflow_flows_received_total[1m]))` |
| Batch size against baseline | `netflow_last_batch_size` and `netflow_flow_baseline` |
| Deviation from baseline (z-score) | `netflow_flow_zscore`, with lines at ±4 |
| Traffic volume by direction | `sum by (direction) (rate(netflow_bytes_total[1m]))` |
| Batches per second by agent | `sum by (agent_id) (rate(netflow_batches_received_total[1m]))` |

"Records per second" counts reported records, not new connections: a connection
that stays open is reported in every batch.

The ±4 lines are fixed in the dashboard. Change them too if you change
`ANOMALY_THRESHOLD`.

## Alerts (`deploy/prometheus/alerts.yml`)

| Alert | Fires when |
|---|---|
| `CollectorDown` | Prometheus can't scrape the collector for 30s |
| `AgentsDisconnected` | Fewer agents are connected than at some point in the last 15 minutes, for 1 minute |
| `FlowAnomaly` | Any agent had an anomalous batch in the last 2 minutes |
| `ArchiveUnhealthy` | Archive writes failed or records were dropped in the last 5 minutes |

They show at http://localhost:9090/alerts. No Alertmanager is configured, so
nothing is sent.
