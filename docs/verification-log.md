# Verification log

A record of what has actually been run and observed, as distinct from what
has merely been written. Kept so future work doesn't have to guess whether a
claim like "the dashboard works" was verified or assumed. The
rule it enforces: nothing is called done from reading code alone.

## Session 5 — reconnects, anomaly detection, pcap mode, deployment (2026-12-29)

- **Compose stack** with three agents: the bundled one, one on the Windows host
  in snapshot mode, and one on the host in pcap mode. Opening 300 local
  connections was logged as `anomaly: spike from workstation: 1192 records,
  expected about 780 (z=10.6)`, and the `FlowAnomaly` alert fired.
- **Reconnect**: after `docker compose restart collector`, all three agents
  reconnected by themselves within about 3 seconds.
- **pcap accuracy** (Linux container): a transfer of 1,000,000 bytes out and
  200,000 bytes back was counted as 1,002,036 sent and 202,088 received. The
  difference is TCP/IP headers. Also ran on Windows with Npcap.
- **Two pcap bugs found by running it**, both invisible to the unit tests at the
  time. At first nothing was recorded, because scapy's protocol modules weren't
  imported. Then the same transfer was counted as 154,224 bytes, because scapy's
  Linux socket has a 64 KB buffer and the kernel dropped the rest. Fixed by
  capturing through libpcap; kernel drops are now logged.
- **pcap without privileges** exits with an error that names the cause.
- **Archival** through the real `google-cloud-storage` client to a GCS emulator
  (`fake-gcs-server`), from a container with a read-only filesystem and no
  capabilities. `docker stop` flushed the buffer to one object, which was read
  back.
- **Kubernetes** (k3s v1.31.4): manifests applied with settings from
  `scripts/render_k8s_settings.sh`, rollout succeeded, and an agent outside the
  cluster streamed through the load balancer and reconnected after its pod was
  deleted. `ARCHIVE_BUCKET` was blank.
- **Dashboard** rendered in headless Chromium with no page errors
  (`docs/images/dashboard.png`). The first render showed that a short spike fell
  between Grafana's default 15s steps; fixed with `timeInterval: 5s`.
- **Not verified**: anything on GCP, and the deploy workflow, which has only been
  linted.

## Session 4 — GKE Autopilot Terraform (2026-10-15)

- `terraform fmt`/`validate` clean. With a short-lived `gcloud` access token,
  ran a read-only `terraform plan` against `netflow-sentry-90462`: **16 to add**
  with `create_cluster=false` (default), **25 to add** with `true`; 0 change /
  0 destroy in both. Nothing was applied, so no GCP resources exist yet and
  the cluster's real create/destroy behaviour is unverified.

## Session 3 — GCS archival (2026-10-15)

Verified without cloud access, using the `ARCHIVE_LOCAL_DIR` sink:

- `ruff check src tests` clean; `pytest` 21 passed (archive batching, retry,
  overflow, GCS client mock, servicer, config).
- Live bare processes: collector (`ARCHIVE_FLUSH_SECONDS=4`) + agent. After
  ~12s `/metrics` showed `netflow_archive_objects_written_total 3`,
  `netflow_archive_records_written_total 637`, failures 0, dropped 0; three
  `flows/dt=.../hour=.../*.ndjson.gz` files existed; the first held 125 valid
  JSON lines of real Windows connections (e.g. `lsass.exe LISTEN`).
- Collector image built with the `[gcp]` extra; `google.cloud.storage` imports
  inside the container.
- Graceful shutdown in the container (`ARCHIVE_FLUSH_SECONDS=3600`, so only the
  final flush can write): `docker stop` produced one archive object with the
  buffered records and exit code 0.
- **Bug found by that test:** the first version used `server.stop(grace=5)`;
  plain `docker stop` killed the container after ~3s (exit 137, nothing
  flushed) while `docker stop -t 30` and `docker kill -s TERM` worked. Fixed by
  lowering the grace to 1s; re-tested: 2s stop, exit 0, records archived.
- **Not verified:** an actual upload to a real GCS bucket, and GCS credentials
  / Workload Identity. Cannot be done until the Terraform is applied.

## Decision — cloud provider pivoted from AWS to GCP (2026-10-14)

The cloud-integration step of the roadmap (archival storage + CI/CD deploy)
was originally planned around AWS (S3/Kinesis Firehose, ECR, ECS/Fargate).
Switched to GCP because the `gcloud` CLI was already set up and
authenticated in this environment, and no AWS-specific code had been
written yet — `infra/` was still an empty placeholder, and the only
AWS-specific artifact anywhere was an unused `aws` extra (`boto3`) in
`pyproject.toml`, which was renamed to `gcp` (`google-cloud-storage`) as
part of this change. No infrastructure of either provider has been
provisioned at this point — this was a planning-only pivot, reflected in
`roadmap.md`, `architecture.md` and `README.md`. Compute
target for the collector deploy was chosen as **GKE Autopilot** (over Cloud
Run or a bare Compute Engine VM) so the collector runs on
Kubernetes — see `roadmap.md` for the reasoning.

## Session 1 — initial build, bare-process smoke test

After scaffolding the full project (proto, agent, collector, Docker,
Compose, Prometheus/Grafana config, CI, tests, README):

1. Created `.venv`, installed `requirements.txt` + `.[dev]` extra.
2. Ran `python scripts/generate_proto.py` — confirmed `flow_pb2.py`,
   `flow_pb2.pyi`, `flow_pb2_grpc.py` were generated in
   `src/netflow_sentry/proto_gen/`.
3. Ran `pytest -v` — all 3 tests passed (`test_capture_flows_builds_records_from_connections`,
   `test_capture_flows_skips_connections_without_laddr`,
   `test_record_batch_increments_counters_per_record`).
4. Started the collector as a **bare local process** (not Docker) —
   confirmed via logs it bound gRPC on `:50051` and Prometheus metrics on
   `:9100`.
5. Started the agent as a **bare local process** pointed at
   `localhost:50051`, `BATCH_FLUSH_SECONDS=2`, ran ~7 seconds, then stopped
   it. Agent logs showed 4 real acked batches against this Windows host's
   actual connection table:
   ```
   ack: success=True records_received=102 msg=ok:batch#1
   ack: success=True records_received=104 msg=ok:batch#2
   ack: success=True records_received=105 msg=ok:batch#3
   ack: success=True records_received=105 msg=ok:batch#4
   ```
6. Hit `http://localhost:9100/metrics` directly and confirmed real output,
   e.g.:
   ```
   netflow_flows_received_total{agent_id="smoke-test-agent",protocol="tcp",status="LISTEN"} 128.0
   netflow_flows_received_total{agent_id="smoke-test-agent",protocol="udp",status="NONE"} 172.0
   netflow_flows_received_total{agent_id="smoke-test-agent",protocol="tcp",status="ESTABLISHED"} 92.0
   netflow_flows_received_total{agent_id="smoke-test-agent",protocol="tcp",status="TIME_WAIT"} 24.0
   netflow_batches_received_total{agent_id="smoke-test-agent"} 4.0
   netflow_active_agents 1.0
   netflow_last_batch_size{agent_id="smoke-test-agent"} 105.0
   ```
7. Killed the collector process, deleted the temporary redirected
   stdout/stderr log files so they wouldn't get committed.
8. `git init`, `git add -A`, one commit: `2394853` "Scaffold netflow-sentry:
   gRPC agent/collector, Prometheus/Grafana, Docker, CI".

**What this proved**: the protobuf schema, codegen pipeline, bidirectional
gRPC streaming, and Prometheus metric-label wiring all work correctly
against real data, end to end — outside of Docker.

**What this didn't prove**: that the Dockerfiles build correctly, that
Compose wiring (service DNS, port mappings, volume mounts) works, or that
Grafana actually renders anything.

## Session 2 — full Compose stack + Grafana visual verification

Goal: close the gap Session 1 left open.

1. `docker compose ps` initially failed — Docker Desktop's daemon wasn't
   running (`failed to connect to the docker API at
   npipe:////./pipe/dockerDesktopLinuxEngine`). Located and launched
   `Docker Desktop.exe`, then polled `docker info` in a background task
   until the daemon came up.
2. `docker compose up --build -d` in `deploy/` — all 4 images built and all
   4 containers started (`deploy-collector-1`, `deploy-agent-1`,
   `deploy-prometheus-1`, `deploy-grafana-1`).
3. `docker compose ps` after a 5s settle — all 4 containers `Up`, none
   restarting.
4. `docker compose logs collector` — confirmed `agent stream opened:
   ipv4:172.19.0.3:39342`, i.e. the containerized agent's gRPC stream
   actually connected to the containerized collector over the Compose
   network.
5. `docker compose logs agent` — confirmed 4 acked batches,
   `records_received=3` each. This is the *correct* number for a container
   with its own isolated network namespace (it only sees its own loopback +
   outbound connections) — documented as expected in `deployment.md`, not
   treated as a discrepancy from Session 1's ~100+ on the bare host.
6. `curl http://localhost:9090/api/v1/targets` → parsed JSON, confirmed job
   `netflow-collector` health = `up`.
7. `curl -u admin:admin http://localhost:3000/api/datasources` → confirmed
   the Prometheus datasource was auto-provisioned (`name: Prometheus, type:
   prometheus, url: http://prometheus:9090`).
8. `curl -u admin:admin http://localhost:3000/api/search?type=dash-db` →
   confirmed the dashboard was auto-provisioned (`NetFlow Sentry Overview`,
   uid `netflow-sentry-overview`).
9. Neither `chromium-cli` nor Playwright was present in the environment.
   Installed Playwright's Chromium browser (`npx playwright install
   --with-deps chromium`) and the `playwright` npm package, then wrote a
   short script to navigate to the dashboard URL with `waitUntil:
   "networkidle"`, wait for the dashboard title text to appear, wait an
   additional 4s for the timeseries panels to finish drawing, and take a
   full-page screenshot; also captured `pageerror` events.
10. Read the resulting screenshot directly (not just checked the script
    exited 0). Confirmed all 5 panels rendered with real data curves — flow
    rate by protocol (tcp/udp lines), flow rate by connection status
    (ESTABLISHED/LISTEN/NONE/SYN_SENT), active agents stat = 1, last batch
    size chart, batches-received-per-agent chart. No "No data" placeholder
    panels. `pageerror` array was empty.
11. Cleanup: removed the temporary `node_modules_tmp/` Playwright install
    directory, confirmed `git status` was clean (no stray files leaked into
    the repo), stopped a leftover background `find /` process from an
    earlier (abandoned) attempt to locate `chromium-cli` on disk.
12. Noticed and fixed an unrelated deprecation warning — `docker-compose.yml`
    had a `version: "3.9"` key that Compose v2 no longer needs and warns
    about on every invocation. Removed it, re-ran `docker compose config
    --quiet` to confirm the file still validates, and committed as `c44591b`
    "Remove obsolete compose version key".

**What this proved**: the Dockerfiles build correctly, Compose's service
discovery and port mappings work, Grafana's datasource/dashboard
provisioning works, and — critically, since provisioning YAML being present
doesn't guarantee a page actually renders — the dashboard visually renders
live data with no errors, confirmed by actually looking at a screenshot
rather than trusting the API responses alone.

**Left running**: the full stack was left up after this session (`docker
compose down` was not run), so `localhost:3000`/`:9090`/`:9100`/`:50051`
were occupied at the end of Session 2. Check `docker compose ps` in
`deploy/` before assuming these ports are free.
