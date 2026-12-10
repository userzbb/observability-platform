# Repository Guidelines

## Project Overview

A small observability platform for a local K3s cluster:

- **kube-prometheus-stack** (Prometheus, Alertmanager, Grafana, node-exporter, kube-state-metrics) managed by **Flux**.
- **alert-gateway**: a Flask service that receives Alertmanager webhooks, deduplicates by `fingerprint + status`, renders Markdown, and posts to DingTalk (or logs in `DRY_RUN`).
- **GitHub Actions** builds/tests the gateway and pushes an image to GHCR.
- **Shell scripts** handle local image loading and a whitelisted `rollout restart` self-heal.

This repo contains the only application code (`alert-gateway-py`) and its manifests; the business voting app lives in `devops-delivery-platform`.

## Architecture & Data Flow

```
K3s nodes/Pods ──scrape──> Prometheus ──rules──> Alertmanager
                                                   │ webhook
                                                   ▼
                                        alert-gateway (2 replicas)
                                          │ dedup TTL 300s
                                          ├─ DRY_RUN=1 → log JSON
                                          └─ DRY_RUN=0 → signed DingTalk

Flux GitRepository (GitHub) → Kustomization ./k8s → gateway objects
                            → HelmRelease 94.7.1 → monitoring stack

GitHub Actions → test (pytest/promtool/yaml) → image → ghcr.io/.../alert-gateway
```

Operational contracts:

- Alertmanager webhook URL: `http://alert-gateway.observability.svc.cluster.local:8080/webhook`.
- Gateway listens on `8080`; Service port is named `http`; ServiceMonitor scrapes `/metrics` every 30s.
- `DRY_RUN=1` means **no outbound DingTalk**, but `/readyz` still returns 200.
- Gateway replicas are per-process for dedup/counters; **never raise gunicorn `--workers`**.
- `readOnlyRootFilesystem: true` requires the `/tmp` emptyDir; gunicorn writes its heartbeat there.
- `auto-heal.sh` is run manually from the control node; it is not a CronJob or Alertmanager receiver.

## Key Directories

| Path | Purpose |
| --- | --- |
| `alert-gateway-py/` | Flask app, Dockerfile, requirements, pytest |
| `k8s/` | Namespace, Secret, gateway Deployment/Service, ServiceMonitor, PrometheusRule |
| `clusters/lab/` | Flux GitRepository/HelmRepository/Kustomization/HelmRelease (bootstrap input) |
| `prometheus/` | Compose-mode `prometheus.yml`, `alertmanager.yml`, `alert-rules.yml` |
| `scripts/` | `auto-heal.sh`, `load-image.sh` |
| `docs/` | Project docs (`architecture`, `runbook`) |
| `docker-compose.yml` | Local 5-container stack (Prometheus/AM/Grafana/node-exporter/gateway) |

No `kustomization.yaml` exists in `k8s/`; Flux generates one from the directory.

## Development Commands

```bash
# Gateway unit tests (host needs Flask; otherwise use the image below)
cd alert-gateway-py && python3 -m pytest -q

# Tests inside the built image (image already contains pytest)
docker run --rm -v "$PWD/alert-gateway-py:/src:ro" -w /src \
  registry.local/devops/alert-gateway:v2 python -m pytest -q -p no:cacheprovider

# Rule syntax (9 rules) — note the entrypoint override
docker run --rm --entrypoint promtool -v "$PWD/prometheus:/p:ro" \
  prom/prometheus:v3.16.0 check rules /p/alert-rules.yml

# YAML parse of manifests used by CI
python3 - <<'PY'
import glob, yaml
for f in ["k8s/gateway.yaml", "clusters/lab/observability.yaml", *glob.glob("prometheus/*.yml")]:
    list(yaml.safe_load_all(open(f)))
print("yaml ok")
PY

# Shell syntax
bash -n scripts/auto-heal.sh scripts/load-image.sh

# Local full stack (ports 8080/9090/9093/3000)
docker compose up -d

# Build + import gateway image into both K3s nodes (lab)
./scripts/load-image.sh

# Apply Flux bootstrap objects (once; Flux reconciles afterwards)
kubectl apply -f clusters/lab/observability.yaml

# Access (no Ingress)
kubectl -n observability port-forward svc/kube-prometheus-stack-prometheus 9090:9090
kubectl -n observability port-forward svc/kube-prometheus-stack-alertmanager 9093:9093
kubectl -n observability port-forward svc/kube-prometheus-stack-grafana 3000:80

# Self-heal (manual)
DRY_RUN=1 ./scripts/auto-heal.sh PodNotReady vote
```

`make` is not used in this repo.

## Code Conventions & Common Patterns

**Python (Flask)**

- Public helpers are type-hinted (`sign`, `render`, `push`, `TTLSet.seen`); route handlers are not.
- Log one JSON object per line with `ensure_ascii=False`; keep keys `event`, `title`, `count`, `err`, `dry_run`.
- `/webhook`: 400 for non-object payloads or empty/non-list `alerts`; 202 on success/dedup/dry-run; **502 only when downstream delivery fails**.
- Counters live in `COUNTERS` under `_COUNTER_LOCK`; `/metrics` is hand-rolled (no `prometheus_client`) and emits `alert_gateway_<key>_total`.
- Dedup is a process-local `TTLSet` keyed by `fingerprint:status`; `DEDUP_TTL` is parsed at import time.
- `DRY_RUN` compares exactly to `"1"`; `PORT` is ignored under gunicorn (bind is hardcoded to 8080).
- Tests reset module globals (`gateway.DEDUP`, `gateway.COUNTERS`) in an autouse fixture; any new mutable global must be reset there.

**Shell**

- `set -euo pipefail`; log one line with timestamp/level/alert/target/msg.
- `auto-heal.sh`: alert + target whitelists, `flock`, precheck `spec.replicas` vs `status.availableReplicas`, `rollout restart/status`, `rollout undo` on failure; exit codes `0` ok/skip, `1` args, `2` precheck, `3` failed+rollback.
- `load-image.sh`: `docker build` → `docker save` → `scp` → `sudo k3s ctr images import`; no registry needed.

**Manifests / rules**

- Alert rules exist in **two places**: `prometheus/alert-rules.yml` (compose) and the inline `PrometheusRule` in `k8s/gateway.yaml`. Change both; CI validates only the compose copy.
- Custom rule groups use the `lab-` prefix to avoid clashing with chart groups.
- `serviceMonitorSelectorNilUsesHelmValues` / `ruleSelectorNilUsesHelmValues` are `false`; that is why the unlabeled ServiceMonitor/PrometheusRule are selected.
- `PodNotReady` must keep the `kube_pod_status_phase{phase=~"Pending|Running|Unknown"}` filter; otherwise Succeeded Job Pods alert forever.
- `DiskWillFillIn4Hours` must keep the `<15%` free-space guard; short-window `predict_linear` otherwise fires with 16 GiB free.
- Flux objects in `clusters/lab/observability.yaml` are applied manually once; `k8s/` is reconciled by Flux with `prune: true`.
- Do not put real DingTalk URLs/secrets in the committed Secret; use placeholders or External Secrets.

**Git**

- Commit style: `feat:`, `fix:`, `ci:`, `docs:`. Keep code, tests, and the matching rule copy in one commit.
- Project docs live in `docs/`; personal notes stay outside at `/root/DevOps/docs/observability-platform/`.

## Important Files

| File | Why |
| --- | --- |
| `alert-gateway-py/app.py` | All gateway behavior: routes, dedup, counters, rendering, DingTalk signing |
| `alert-gateway-py/Dockerfile` | uv multi-stage, uid 10001, **`--workers 1 --threads 8`** |
| `alert-gateway-py/test_app.py` | 6 pytest cases; state reset fixture |
| `k8s/gateway.yaml` | Deployment/Service/Secret/ServiceMonitor + inline 9 rules |
| `clusters/lab/observability.yaml` | Flux source/Helm release; chart 94.7.1 and Alertmanager route live here |
| `prometheus/alert-rules.yml` | Compose twin of the inline rules |
| `prometheus/alertmanager.yml` | Compose route/receivers/inhibit |
| `scripts/auto-heal.sh` | Whitelisted restart + rollback; manual invocation |
| `scripts/load-image.sh` | Builds `registry.local/devops/alert-gateway:v2` and imports to nodes |
| `.github/workflows/ci.yml` | pytest/promtool/YAML + GHCR image push |
| `docker-compose.yml` | Local stack; Prometheus 2.54/AM 0.27/Grafana 11 |
| `docs/runbook.md` | Versions, measured results, production path |

## Runtime/Tooling Preferences

- **Gateway**: Python 3.12, Flask 3.0.3, requests 2.32.3, gunicorn 23.0.0, pytest 8.3.3.
- **Cluster**: K3s v1.37.3+k3s1, Flux 2.10.1, kube-prometheus-stack **94.7.1**, Prometheus 3.16.0, Alertmanager 0.35.1, Grafana 13.4.0.
- **CI**: Ubuntu runner, `prom/prometheus:v3.16.0` only for `promtool`; image pushed to GHCR (`ghcr.io/<owner>/<repo>/alert-gateway:<sha>` and `:latest`).
- **Deployed image**: `registry.local/devops/alert-gateway:v2`, imported with `k3s ctr images import` because the lab has no registry; `imagePullPolicy: IfNotPresent`.
- **Compose** uses older images (Prometheus 2.54.1, Alertmanager 0.27.0, Grafana 11.2.0) for local iteration only.
- No Node/Bun/Go toolchain; everything is Python, YAML, and Bash.

## Testing & QA

Automated:

| Check | Command | Expectation |
| --- | --- | --- |
| Unit tests | `cd alert-gateway-py && python -m pytest -q` | 6 passed |
| Rule syntax | `promtool check rules prometheus/alert-rules.yml` | 9 rules, SUCCESS |
| YAML parse | CI heredoc | `yaml ok` |
| Shell syntax | `bash -n scripts/*.sh` | no output |
| CI `test` job | GitHub Actions | pytest + promtool + YAML pass |
| CI `image` job | GitHub Actions | builds and pushes GHCR tags |

Manual acceptance (verified 2026-12-10):

```bash
kubectl -n observability get pods                 # 9 Running (gateway 2)
kubectl -n flux-system get gitrepository,kustomization,helmrelease -A
# Prometheus /targets: 19/19 UP
# Alertmanager → gateway: POST /api/v2/alerts, check gateway logs and counters
# Dedup: first webhook sent, second {"deduped":1}; counters 2 received / 1 sent / 1 deduped
# Flux drift: scale deploy alert-gateway --replicas=0 → 2/2 restored (~56s)
# auto-heal: healthy skip; success 41s exit 0; bad image → rollout undo exit 3
```

No coverage tooling, linting, or schema validation is configured.

## Known Gaps & Traps

1. **Dedup writes before delivery.** `TTLSet.seen()` inserts the key immediately, while the module docstring/README claim “only after success”. A downstream 502 therefore suppresses Alertmanager’s retry for `DEDUP_TTL`. Fixing means splitting check/add and updating the dedup test/counter semantics — do not just edit the docstring.
2. **502 path can exceed Alertmanager’s timeout.** 3 attempts × 3s + sleeps ≈ 12.5s vs default 10s. Tune timeouts if reliability matters.
3. **`auto-heal.sh` is not wired** to Alertmanager/gateway; it is manual. Its alert whitelist still contains `ResultServiceDown`, but the current rules define `DeploymentUnavailable`, so that path can never match a real alert.
4. **Image mismatch.** Cluster runs `registry.local/...:v2`; CI publishes GHCR. Changing deployed code requires rebuilding/re-importing (or switching the manifest to GHCR + pull secret).
5. **Rules are duplicated.** CI promtool-validates only `prometheus/alert-rules.yml`, not the inline `PrometheusRule`; drift is possible.
6. **`/webhook` has no auth.** Do not expose the Service outside the cluster.
7. **DRY_RUN skews metrics**: it bumps `sent_total` while the response reports `sent: 0`.
8. **Compose `kubernetes-pods` job is dead config** (no cluster credentials; broken `__address__` relabel). K8s uses ServiceMonitors.
9. **NTP alert is real** in this lab: chrony cannot select a stable source through VMware NAT (`Reference ID 0000`); do not silence it in rules.
