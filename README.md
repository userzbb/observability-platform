# observability-platform

K3s 集群的**指标采集 → 告警分级 → Webhook 网关 → 自愈闭环**。监控栈由 **Flux** 的 `HelmRelease` 管理（GitOps），告警网关与自愈脚本是自研组件。

参考 [DevOps-Projects · DevOps-Project-24](https://github.com/NotHarshhaa/DevOps-Projects/tree/master/DevOps-Project-24) 的 Prometheus + Grafana + Alertmanager 组合与 [DevOps-Project-40](https://github.com/NotHarshhaa/DevOps-Projects/tree/master/DevOps-Project-40) 的 Helm 监控接入方式；去掉了 AWS/EKS，改为本地 K3s + Flux。

## 链路

```mermaid
flowchart LR
  ne[Node Exporter] --> prom[Prometheus]
  ksm[kube-state-metrics] --> prom
  app["vote / result /metrics"] --> prom
  prom -->|rules| am[Alertmanager]
  am -->|webhook JSON| gw[alert-gateway<br/>Flask]
  gw -->|签名 + Markdown| ding[(钉钉群)]
  am -.->|critical 告警| heal[auto-heal.sh]
  heal -->|白名单 + 前置检查| k8s[K3s]
  k8s -.->|rollout restart| app
  prom --> graf[Grafana]
```

## 两种运行方式

| 方式 | 适用 | 组件 |
| --- | --- | --- |
| `docker compose up` | 本地迭代网关与规则，不依赖集群 | Prometheus、Alertmanager、Grafana、Node Exporter、gateway |
| Flux + K3s | 集群内实际运行，GitOps 管理 | kube-prometheus-stack（HelmRelease）+ 自研 gateway Deployment |

```bash
# 方式一：本机 5 个容器，3 分钟看到告警
cp .env.example .env        # 填 DINGTALK_WEBHOOK / DINGTALK_SECRET，或直接 DRY_RUN=1
docker compose up -d
open http://localhost:9090  # Prometheus
open http://localhost:3000  # Grafana，admin / admin
open http://localhost:9093  # Alertmanager

# 方式二：Flux 接管监控栈
flux install
kubectl apply -f clusters/lab/
flux get helmreleases -A -w
kubectl -n observability get pods
```

## 目录

```
alert-gateway-py/   Flask 网关 + 单测 + uv 多阶段镜像
prometheus/         prometheus.yml、alert-rules.yml、alertmanager.yml
clusters/lab/       Flux GitRepository / HelmRepository / HelmRelease / Kustomization
k8s/                网关的 Deployment/Service/Secret 与 PrometheusRule
scripts/            auto-heal.sh（白名单 + 前后校验 + 回滚）
docs/runbook.md     部署、验收与常见告警处置
docker-compose.yml  本地全栈
```

## 网关为什么自己写

现成的 alertmanager-webhook-dingtalk 也能用，但我想控制三件事：

1. **去重**：按 `fingerprint + status` 做 TTL，避免 `repeat_interval` 刷屏；
2. **降级**：下游失败返回 502 让 Alertmanager 重投，成功后才写去重缓存；
3. **可观测**：自己暴露 `alert_gateway_{received,sent,deduped,failed}_total`，网关本身也能被监控。

## 关键取舍

- **Pull 模型**：Prometheus 主动抓取，目标挂了表现为 `up == 0`，天然带健康信号；Zabbix 的 Push/Agent 模型需要额外的心跳判断。
- **告警分级**：`critical` 10s 一次、`warning` 5 分钟聚合、`info` 直接丢弃；`inhibit_rules` 让同一实例的 warning 被 critical 压制。
- **自愈不是万能**：只对白名单内的 Deployment 执行 `rollout restart`，执行前后各查一次可用副本；失败自动 `rollout undo` 并二次告警。数据库、有状态服务一律不允许自动重启。
- **Flux 与 Argo CD 分工**：监控栈有 CRD 和安装顺序（operator → CR），用 `HelmRelease` + `dependsOn` 表达更直接；业务应用在 `devops-delivery-platform` 里由 Argo CD 管。

## 验证

```bash
cd alert-gateway-py && python3 -m pytest -q
python3 -c "import yaml,sys;[yaml.safe_load(open(f)) for f in sys.argv[1:]]" prometheus/*.yml
bash -n scripts/auto-heal.sh
promtool check rules prometheus/alert-rules.yml   # 有 promtool 时
kubectl apply --dry-run=client -f k8s/
flux build kustomization observability --path clusters/lab >/dev/null  # 可选
```
