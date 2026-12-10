# observability-platform

K3s 集群的**指标采集 → 告警分级 → Webhook 网关 → 自愈闭环**。监控栈由 **Flux** 的 `HelmRelease` 管理（GitOps），告警网关与自愈脚本是自研组件。

参考 [DevOps-Projects · DevOps-Project-24](https://github.com/NotHarshhaa/DevOps-Projects/tree/master/DevOps-Project-24) 的 Prometheus + Grafana + Alertmanager 组合与 [DevOps-Project-40](https://github.com/NotHarshhaa/DevOps-Projects/tree/master/DevOps-Project-40) 的 Helm 监控接入方式；去掉了 AWS/EKS，改为本地 K3s + Flux。

## 链路

```mermaid
flowchart LR
  ne[Node Exporter] --> prom[Prometheus]
  ksm[kube-state-metrics] --> prom
  gwmetrics["alert-gateway /metrics"] --> prom
  prom -->|rules| am[Alertmanager]
  am -->|webhook JSON| gw[alert-gateway<br/>Flask]
  gw -->|签名 + Markdown| ding[(钉钉群)]
  am -.->|critical 告警| heal[auto-heal.sh]
  heal -->|白名单 + 前置检查| k8s[K3s]
  k8s -.->|rollout restart| app
  prom --> graf[Grafana]
```

## 本 lab 实际拓扑（2026-12）

| 主机 | 地址 | 角色 | 实测 |
| --- | --- | --- | --- |
| `ops-01` | 192.168.159.130 | Git 源（git-shell 裸仓库）、镜像构建、kubectl | 8C / 11G |
| `k3s-master` | 192.168.159.131 | K3s server、Flux、监控栈 | 4C / 7G |
| `k3s-worker` | 192.168.159.132 | K3s agent、业务 Pod | 4C / 7G |

没有 GitLab：Flux 的 `GitRepository` 指向控制节点上的裸仓库（`ssh://git@192.168.159.130/srv/git/observability-platform.git`）。迁移到 GitLab 时只改 `clusters/lab/observability.yaml` 里的 `url` 与 `secretRef`。

没有钉钉机器人：网关以 `DRY_RUN=1` 运行，告警只写日志并通过 `/metrics` 计数，验证链路不需要外部凭证。

## 两种运行方式

| 方式 | 适用 | 组件 |
| --- | --- | --- |
| `docker compose up` | 本地迭代网关与规则，不依赖集群 | Prometheus、Alertmanager、Grafana、Node Exporter、gateway |
| Flux + K3s | 集群内实际运行，GitOps 管理 | kube-prometheus-stack 94.7.1（HelmRelease）+ 自研 gateway Deployment |

### 方式一：单机 5 个容器

```bash
cp .env.example .env        # 填 DINGTALK_WEBHOOK / DINGTALK_SECRET，或保持 DRY_RUN=1
docker compose up -d
open http://localhost:9090  # Prometheus
open http://localhost:3000  # Grafana，admin / admin
open http://localhost:9093  # Alertmanager
```

### 方式二：Flux 接管监控栈

```bash
# 1. 构建网关镜像并导入两个 K3s 节点（节点没有 registry，直接进 containerd）
./scripts/load-image.sh

# 2. 安装 Flux（一次性）
kubectl apply -f https://github.com/fluxcd/flux2/releases/latest/download/install.yaml
kubectl -n flux-system wait --for=condition=available deploy --all --timeout=300s

# 3. 给 Flux 一个能读裸仓库的 SSH 凭证（见下方“Git 源”）
kubectl -n flux-system create secret generic obs-git-auth \
  --from-file=identity=/etc/flux/obs-git-key \
  --from-file=known_hosts=/etc/flux/known_hosts

# 4. 声明监控栈与网关
kubectl create namespace observability --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f clusters/lab/observability.yaml
kubectl -n observability get helmrelease,pods -w
```

访问（不暴露 Ingress，全部 port-forward）：

```bash
kubectl -n observability port-forward svc/kube-prometheus-stack-prometheus 9090:9090 &
kubectl -n observability port-forward svc/kube-prometheus-stack-alertmanager 9093:9093 &
kubectl -n observability port-forward svc/kube-prometheus-stack-grafana 3000:80 &
open http://localhost:9090/targets   # 确认 node-exporter / kube-state-metrics / alert-gateway 都是 UP
```

## Git 源（lab 变通）

目标机没有 GitLab，但 Flux 需要一个 Git URL。lab 用控制节点已有的 sshd + `git-shell`：

```bash
sudo useradd -m -s /usr/bin/git-shell git
sudo mkdir -p /srv/git/observability-platform.git
sudo git init --bare /srv/git/observability-platform.git
sudo chown -R git:git /srv/git

sudo ssh-keygen -t ed25519 -f /etc/flux/obs-git-key -N ''
sudo install -d -m 700 -o git -g git /home/git/.ssh
sudo sh -c 'cat /etc/flux/obs-git-key.pub >> /home/git/.ssh/authorized_keys'
sudo chown git:git /home/git/.ssh/authorized_keys

ssh-keyscan -t ed25519 192.168.159.130 | sudo tee /etc/flux/known_hosts

# 把本仓库推到裸仓库（之后改清单 → push → Flux 1 分钟内收敛）
git push /srv/git/observability-platform.git main
sudo chown -R git:git /srv/git/observability-platform.git
```

生产直接换成 GitLab/Gitea 的仓库地址和 Deploy Token，其他对象不变。

## 目录

```
alert-gateway-py/   Flask 网关 + 单测 + uv 多阶段镜像
prometheus/         prometheus.yml、alert-rules.yml、alertmanager.yml（compose 用）
clusters/lab/       Flux GitRepository / HelmRepository / HelmRelease / Kustomization
k8s/                网关 Deployment/Service/Secret/ServiceMonitor/PrometheusRule
scripts/            load-image.sh、auto-heal.sh
docs/               architecture.md、runbook.md（部署与实测）
docker-compose.yml  本地全栈
```

## 网关为什么自己写

现成的 alertmanager-webhook-dingtalk 也能用，但我想控制三件事：

1. **去重**：按 `fingerprint + status` 做 TTL，避免 `repeat_interval` 刷屏；
2. **降级**：下游失败返回 502 让 Alertmanager 重投，成功后才写去重缓存；
3. **可观测**：自己暴露 `alert_gateway_{received,sent,deduped,failed}_total`，网关本身也被 ServiceMonitor 抓取。

## 关键取舍

- **Pull 模型**：Prometheus 主动抓取，目标挂了表现为 `up == 0`，天然带健康信号；Zabbix 的 Push/Agent 模型需要额外的心跳判断。
- **告警分级**：`critical` 10s 一次、`warning` 5 分钟聚合、`info` 直接丢弃；`inhibit_rules` 让同一实例的 warning 被 critical 压制。
- **规则必须对应真实指标**：上游 vote/result 镜像没有 `/metrics`，所以删掉了 `votes_requeued_total` 这类虚构规则，改为 kube-state-metrics 的 `kube_deployment_status_replicas_available`。NodeDown 用 `job=~"node|node-exporter"` 同时兼容 compose 与 Helm。
- **自愈不是万能**：只对白名单内的 Deployment 执行 `rollout restart`，执行前后各查一次可用副本；失败自动 `rollout undo` 并二次告警。数据库、有状态服务一律不允许自动重启。
- **Flux 与 Argo CD 分工**：监控栈有 CRD 和安装顺序，用 `HelmRelease` + `dependsOn` 表达更直接；业务应用在 `devops-delivery-platform` 里由 Argo CD 管。

## 验证

```bash
docker build -t registry.local/devops/alert-gateway:dev alert-gateway-py
docker run --rm -v "$PWD/alert-gateway-py:/src:ro" -w /src \
  registry.local/devops/alert-gateway:dev python -m pytest -q -p no:cacheprovider
python3 -c "import yaml,sys;[list(yaml.safe_load_all(open(f))) for f in sys.argv[1:]]" \
  k8s/gateway.yaml clusters/lab/observability.yaml prometheus/*.yml
bash -n scripts/auto-heal.sh
helm template kps prometheus-community/kube-prometheus-stack --version 94.7.1 \
  -f <(python3 -c "import yaml;print(yaml.safe_dump([d for d in yaml.safe_load_all(open('clusters/lab/observability.yaml')) if d['kind']=='HelmRelease'][0]['spec']['values']))") >/dev/null
```
