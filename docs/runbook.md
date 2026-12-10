# Runbook：从空环境到可验证告警

本文记录 2026-12-10 在真实 homelab 上的完整落地过程与实测数据。命令可直接复制；涉及环境差异的地方标注了“lab 变通”与“生产做法”。

## 版本基线

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| OS | Ubuntu 26.04.1 LTS | 内核 7.0.0-44 |
| K3s | v1.37.3+k3s1 | 1 server + 1 agent |
| Flux | 2.10.1 | source-controller v1.10.2 |
| kube-prometheus-stack | 94.7.1 | HelmRelease |
| Prometheus / Alertmanager / Grafana | 3.16.0 / 0.35.1 / 13.4.0 | chart 默认镜像 |
| alert-gateway | `registry.local/devops/alert-gateway:v2` | 自研，单 worker + 8 线程 |

官方依据（安装前先看）：

- Flux 安装与版本要求：<https://fluxcd.io/flux/installation/>（2.10 要求 Kubernetes ≥ 1.35；`kubectl apply install.yaml` 属于官方 Dev install）
- Flux generic Git server bootstrap：<https://fluxcd.io/flux/installation/bootstrap/generic-git-server/>
- kube-prometheus-stack values：<https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack>
- Prometheus 告警规则语法：<https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/>

## 0. 前置条件

- 三台机器：`.130` 控制节点（Docker、kubectl、SSH 私钥），`.131/.132` 为 K3s 节点。
- `KUBECONFIG` 指向 K3s server 的 kubeconfig；本文用 `export KUBECONFIG=/root/DevOps/devops-delivery-platform/kubeconfig`。
- 控制节点能 SSH 到两个节点（本项目假设 `ubuntu` + `~/.ssh/devops_lab`）。
- 节点能拉取 `docker.io`、`quay.io`、`ghcr.io` 镜像。

## 1. 构建并导入网关镜像（lab 变通）

节点没有 registry，镜像直接进 containerd：

```bash
cd /root/DevOps/observability-platform
./scripts/load-image.sh          # 构建 :v2，scp 到两个节点并 k3s ctr images import
```

验证：

```bash
ssh ubuntu@192.168.159.131 'sudo k3s crictl images | grep alert-gateway'
# registry.local/devops/alert-gateway  v2  ...
```

生产做法：CI 构建并 push 到 Harbor/GitLab Registry，Deployment 用 `imagePullSecrets`，不要手工导入节点。

## 2. 安装 Flux

官方 Dev install（不把 Flux 清单写回 Git）：

```bash
kubectl apply -f https://github.com/fluxcd/flux2/releases/latest/download/install.yaml
kubectl -n flux-system wait --for=condition=available deploy --all --timeout=300s
```

实测 7 个控制器全部 `1/1 Running`，耗时约 100 秒（镜像拉取）。

生产做法：用 `flux bootstrap gitlab` 或 `flux bootstrap git`，控制器由 Git 自管理，升级也走 git push；Dev install 仅适合验证。

## 3. 准备 Git 源

### lab：控制节点裸仓库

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
git push /srv/git/observability-platform.git main
sudo chown -R git:git /srv/git/observability-platform.git
```

Flux 凭据（`identity` + `known_hosts` 两个 key）：

```bash
kubectl -n flux-system create secret generic obs-git-auth \
  --from-file=identity=/etc/flux/obs-git-key \
  --from-file=known_hosts=/etc/flux/known_hosts
```

`clusters/lab/observability.yaml` 中对应：

```yaml
url: ssh://git@192.168.159.130/srv/git/observability-platform.git
secretRef: {name: obs-git-auth}
```

### 生产：GitLab / Gitea

- 建 Deploy Token（只读仓库），`flux bootstrap gitlab --token-auth ...`；
- 或沿用上面的 `GitRepository` 写法，把 URL/secret 换成 GitLab 的 HTTPS + token；
- Flux 只需要读权限；写入由 CI/开发者完成。

## 4. 部署监控栈与网关

```bash
kubectl create namespace observability --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f clusters/lab/observability.yaml
kubectl -n observability get helmrelease,pods -w
```

期望：

```text
helmrelease/kube-prometheus-stack   True   Helm install succeeded ... chart 94.7.1
kustomization/observability-apps   Ready  Applied revision: main@sha1:<commit>
```

实测结果（2026-12-10）：

| 指标 | 实测值 |
| --- | --- |
| HelmRelease | `Ready=True`，chart 94.7.1 |
| Kustomization | `Ready=True / Healthy=True` |
| 监控命名空间 Pod | 9 个，全部 Ready（gateway 2 副本） |
| Prometheus targets | 19 个，19 个 UP |
| 自定义规则 | `lab-node.rules` 4 条、`lab-kubernetes.rules` 3 条、`lab-app.rules` 2 条 |
| Grafana | `/api/health` → `database: ok`，version 13.4.0 |
| 节点 CPU（5m 均值） | .131 5%，.132 2% |
| 节点内存 | .131 30%，.132 23% |
| 监控 Pod 内存 | Grafana 388Mi、gateway 41Mi+40Mi、KSM 21Mi、operator 22Mi |

## 5. 验证告警链路

### 5.1 Alertmanager → gateway

```bash
kubectl -n observability port-forward svc/kube-prometheus-stack-alertmanager 19093:9093 &
curl -XPOST http://127.0.0.1:19093/api/v2/alerts -H 'Content-Type: application/json' -d '[{
  "labels":{"alertname":"LabSmokeTest","severity":"critical","instance":"lab-test"},
  "annotations":{"summary":"smoke test"}
}]'
```

实测：网关日志出现 `[CRITICAL] 1 条告警触发`；`DRY_RUN=1` 下只写日志、不外呼。

### 5.2 去重

直接打网关（同一 fingerprint + status 两次）：

```bash
curl -XPOST http://127.0.0.1:18091/webhook -H 'Content-Type: application/json' -d '{"alerts":[{...}]}'
```

实测：

```text
第一次 {"dry_run":true,"ok":true,"sent":0}
第二次 {"deduped":1,"ok":true,"sent":0}

alert_gateway_received_total 2
alert_gateway_sent_total     1
alert_gateway_deduped_total  1
```

> 去重是进程内状态，已改为 gunicorn 单 worker；2 个副本之间仍可能各发一次。生产应放 Redis 或调大 `group_wait`。

### 5.3 Grafana

```bash
kubectl -n observability port-forward svc/kube-prometheus-stack-grafana 3000:80 &
curl -u admin:admin http://127.0.0.1:3000/api/health
curl -u admin:admin http://127.0.0.1:3000/api/datasources
```

实测 datasources 已自动包含 Prometheus 与 Alertmanager。

## 6. 验证 Flux 自愈

```bash
kubectl -n observability scale deploy alert-gateway --replicas=0
# 等待 1 分钟（Kustomization interval）
kubectl -n observability get deploy alert-gateway
```

实测：56 秒后恢复 `2/2 Ready`，Kustomization `Ready=True / Healthy=True`。

## 7. 验证 auto-heal.sh

| 场景 | 命令 | 实测 |
| --- | --- | --- |
| 健康 | `DRY_RUN=1 ./scripts/auto-heal.sh PodNotReady vote` | `deployment healthy, no action`，exit 0 |
| 告警不在白名单 | `./scripts/auto-heal.sh NotAllowed vote` | `alert not whitelisted`，exit 0 |
| 目标不在白名单 | `./scripts/auto-heal.sh PodNotReady db` | `target not whitelisted`，exit 0 |
| 不健康 + dry-run | 缺失镜像的 deployment | `dry-run, would restart`，exit 0 |
| 重启成功 | readiness 延迟 30s 的 deployment | `heal succeeded`，41 秒，exit 0 |
| 重启失败 | 缺失镜像且无可用副本 | `rollout` 超时 → `rollout undo`，exit 3 |

审计日志默认 `/var/log/auto-heal.log`，每行包含时间、级别、alert、target、结果。

## 8. 生产运行方式（真实环境）

1. **Git**：GitLab/Gitea，`flux bootstrap gitlab`；不要用控制节点裸仓库。
2. **镜像**：CI push 到 Harbor/GitLab Registry，用不可变 tag（commit sha），`imagePullSecrets` 拉取；不要 `ctr import`。
3. **密钥**：钉钉 webhook 用 External Secrets/Sealed Secrets 注入，禁止明文进 Git；`DRY_RUN` 必须为 0。
4. **入口**：Grafana/Prometheus/Alertmanager 走 Ingress + TLS + SSO；不要长期依赖 `port-forward`。
5. **高可用**：Alertmanager 3 副本；Prometheus 至少 2 副本 + 远端存储（Thanos/Mimir）或 PVC；Grafana 持久化。
6. **告警规则**：先在 `/graph` 验证 PromQL 有数据再落规则；规则变更走 Git review。
7. **升级**：改 chart 版本 → Git push → Flux 自动升级；回滚用 `flux suspend`/`helm rollback`/git revert。
8. **多集群**：Prometheus 联邦或 remote write；Flux 按集群目录拆分。

## 9. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| Kustomization `no matches for kind PrometheusRule` | CRD 尚未安装 | 等 HelmRelease 安装 CRD，Flux 会自动重试；或加 `dependsOn` |
| Pod `ImagePullBackOff: registry.local` | 节点没有镜像/仓库 | lab 用 `load-image.sh`；生产配 registry 与 `imagePullSecrets` |
| gateway `/readyz` 503 | 未配置 webhook 且 `DRY_RUN!=1` | lab 保持 `DRY_RUN=1`；生产注入真实 webhook |
| 告警没到网关 | 路由/分组/抑制 | 看 `/api/v2/alerts`、`/api/v2/status` 的 route；确认 `severity` 匹配 |
| 计数器与日志对不上 | 曾用多 worker | 已改单 worker；确认镜像为 `v2` |
| Grafana 镜像拉取慢 | 节点到 docker.io 慢 | 预拉镜像导入节点，或使用内网 registry |

## 10. 已知限制（lab）

- 单 master，无 API 高可用。
- Prometheus/Alertmanager 用 emptyDir，Pod 重建丢 3 天数据。
- Alertmanager 单副本，抑制/静默可用但无 HA。
- 网关 2 副本 + 进程内去重，可能重复推送一次。
- 本地裸仓库无备份、无权限分级，仅用于验证 GitOps 链路。
- **`NodeClockNotSynchronising` 仍会触发（实测）**：VMware NAT 把 `ntp.aliyun.com` 解析到 `198.18.2.14`，chrony 能收到包（reach 177），但 source 一直是 `^-`，`chronyc tracking` 为 `Reference ID 0000 / Stratum 0`，offset 约 -3.4s；即使加 `maxdistance 16` + `makestep` 也未选中。生产应指向内网 NTP（如 `ntp.corp.local`）。这是真实环境告警，不是规则误报。
- `DiskWillFillIn4Hours` 在实测中出现假阳性（16GiB 空闲仍触发），已加“根分区空闲 <15%”门槛并改用 6h 趋势窗口。
