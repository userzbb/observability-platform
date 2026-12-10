# 架构与告警生命周期

## 组件

| 组件 | 部署方式 | 作用 | 资源上限 |
| --- | --- | --- | --- |
| Prometheus | `kube-prometheus-stack` HelmRelease | 抓取、规则求值、3 天本地保留 | 1.2G / 1C |
| Alertmanager | 同上 | 分组、抑制、去重、投递 | 128M / 200m |
| Grafana | 同上 | 看板（admin/admin，仅 lab） | 256M / 300m |
| node-exporter | 同上 | 节点 CPU/内存/磁盘 | 默认 |
| kube-state-metrics | 同上 | Deployment/Pod 状态 | 默认 |
| alert-gateway | `k8s/gateway.yaml`（Flux 同步） | 去重、格式化、钉钉投递、自身指标 | 128M / 200m |
| Flux | `flux-system` | GitRepository → Kustomization → HelmRelease | 约 250M |

没有 GitLab：`GitRepository` 指向控制节点 `.130` 上的裸仓库（`ssh://git@192.168.159.130/srv/git/observability-platform.git`）。生产换成 GitLab 只改 URL 与 secret。

## 抓取路径

- **ServiceMonitor**：`alert-gateway` 暴露 `/metrics`，由 `k8s/gateway.yaml` 的 ServiceMonitor 选中；HelmRelease 里 `serviceMonitorSelectorNilUsesHelmValues: false`，所以不需要 `release` 标签。
- **PrometheusRule**：`k8s/gateway.yaml` 内联 9 条规则；`ruleSelectorNilUsesHelmValues: false` 让 Prometheus 选中它。
- **不使用** `prometheus.io/scrape` 注解：kube-prometheus-stack 默认不认这套注解，避免“看起来配了、实际没抓”。
- **job 命名**：compose 是 `job="node"`，Helm 是 `job="node-exporter"`，规则用 `=~"node|node-exporter"` 兼容两者。

## 告警生命周期

```mermaid
sequenceDiagram
  participant P as Prometheus
  participant A as Alertmanager
  participant G as alert-gateway
  participant D as 钉钉
  P->>A: firing / resolved（按 rules 求值）
  A->>A: group_by + group_wait + inhibit
  A->>G: webhook JSON（send_resolved）
  G->>G: fingerprint+status 5 分钟 TTL
  G->>D: 签名 Markdown（DRY_RUN=0 时）
  G-->>A: 202 成功 / 502 触发重投
```

- **去重**：`fingerprint + status` 的进程内 TTL；gunicorn 单 worker 保证同一 Pod 内一致，2 副本之间仍可能重复一次，生产应放 Redis 或调大 `group_wait`。
- **重试语义**：只有下游成功才写去重缓存；失败返回 502，让 Alertmanager 重投。顺序反了会“第一次失败、后面全被去重”。
- **抑制**：同一 `alertname + instance` 的 warning 被 critical 压掉。
- **恢复通知**：`send_resolved: true`，恢复与触发走同一网关。

## GitOps 归属

| 对象 | 管理者 | 说明 |
| --- | --- | --- |
| 监控栈（含 CRD） | Flux `HelmRelease` | chart 94.7.1；`crds: CreateReplace` |
| 网关、ServiceMonitor、PrometheusRule | Flux `Kustomization`（`./k8s`） | `prune: true`、`targetNamespace: observability` |
| 业务应用 | Argo CD（另一个项目） | 不要与 Flux 管同一批资源 |
| 告警网关镜像 | 手动 `scripts/load-image.sh` | 节点无 registry；生产改 registry + imagePullSecret |

## 自愈边界

`scripts/auto-heal.sh` 只处理白名单 `PodCrashLooping / PodNotReady / ResultServiceDown` 与 `vote / result` 两个 Deployment：

1. 告警与目标双白名单；
2. `flock` 保证同一时间只有一个动作；
3. 前置检查：`availableReplicas >= spec.replicas` 时直接跳过；
4. `rollout restart` + `rollout status`；失败 `rollout undo` 并返回 3。

数据库、有状态服务、非白名单 Deployment 一律不自动重启。

## 资源与访问

- 两个 K3s 节点各 4C/7G；Prometheus 1.2G 上限，整套监控约 2–3G。
- 不暴露 Ingress，全部 `kubectl port-forward`：Prometheus 9090、Alertmanager 9093、Grafana 3000。
- 网关 `DRY_RUN=1` 时不外呼，`/readyz` 仍返回 200，方便无钉钉环境验证整条链路。
