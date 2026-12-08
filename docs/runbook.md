# 运行手册(Runbook)

监控栈的部署、验收与常见告警处置。

## 部署

### 前置

- 已有可用的 K3s 集群与 `kubectl` 权限
- 已安装 Flux CLI(仅 bootstrap 需要)
- 节点可拉取 `quay.io/prometheus/*`、`grafana/*`、`docker.io/*`

### 1. 部署网关

```bash
kubectl apply -f k8s/gateway.yaml
kubectl -n observability get deploy,po,svc
curl -s http://<node-ip>:30080/healthz
```

把 Secret 里的 `DINGTALK_WEBHOOK` / `DINGTALK_SECRET` 换成真实值：

```bash
kubectl -n observability create secret generic alert-gateway-secret \
  --from-literal=DINGTALK_WEBHOOK='https://oapi.dingtalk.com/robot/send?access_token=...' \
  --from-literal=DINGTALK_SECRET='SEC...' \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n observability rollout restart deploy/alert-gateway
```

### 2. 用 Flux 部署监控栈

```bash
flux install
kubectl apply -f clusters/lab/observability.yaml
flux -n flux-system get kustomizations
kubectl -n observability get helmrelease
```

验收：

```bash
kubectl -n observability get pods
kubectl -n observability port-forward svc/kube-prometheus-stack-grafana 3000:80
# 浏览器 http://localhost:3000，默认 admin / 见 values 中的密码
```

### 3. 本地全栈(不依赖集群)

```bash
cp .env.example .env
docker compose up -d
curl -s localhost:8090/healthz
curl -s localhost:9090/-/ready
```

## 告警规则

`prometheus/alert-rules.yml` 共 9 条：

| 规则 | 条件 | 级别 |
| --- | --- | --- |
| NodeDown | `up{job="node"} == 0` | critical |
| HighCPU | CPU 使用率 > 85% 持续 10m | warning |
| HighMemory | 可用内存 < 10% 持续 10m | warning |
| DiskWillFill | 磁盘可用 < 15% 持续 15m | warning |
| PodCrashLooping | 重启速率 > 0 持续 15m | critical |
| PodNotReady | Pod 15m 未 Ready | warning |
| DeploymentReplicasMismatch | 期望副本 ≠ 可用副本持续 15m | warning |
| ResultServiceDown | `up{job="result"} == 0` 持续 2m | critical |
| VoteRequeueGrowing | 重入队速率 > 0.1/s 持续 5m | warning |

## 告警链路

```
Prometheus → Alertmanager → alert-gateway(去重/签名/重试) → 钉钉
                                   ↓ 失败返回 502
                              Alertmanager 重投
```

## 常见告警处置

### NodeDown

1. `ping <instance>` / `ssh <instance> uptime`
2. 节点恢复后确认 `kubectl get nodes`
3. 检查 Node Exporter DaemonSet：`kubectl -n observability get ds`

### PodCrashLooping

```bash
kubectl -n voting describe pod <pod>
kubectl -n voting logs <pod> --previous --tail=100
```

常见原因：镜像拉取失败、配置缺失、依赖未就绪。

### ResultServiceDown

1. `kubectl -n voting get deploy/result`
2. `kubectl -n voting logs deploy/result`
3. 检查 Service/Endpoints：`kubectl -n voting get endpoints result`

### 网关不推消息

1. `curl -s <gateway>/readyz` → 503 说明未配置 webhook
2. 看网关日志：`kubectl -n observability logs deploy/alert-gateway`
3. 手动重放：

```bash
curl -s -X POST <gateway>/webhook -H 'Content-Type: application/json' \
  -d '{"alerts":[{"status":"firing","fingerprint":"manual-1","labels":{"alertname":"NodeDown","severity":"critical","instance":"test"},"annotations":{"summary":"manual test"}}]}'
```

### 告警重复刷屏

- Alertmanager 侧：确认 `inhibit_rules` 生效
- 网关侧：确认 `DEDUP_TTL` 大于 `repeat_interval`

## 自愈

```bash
# 预演，不执行
DRY_RUN=1 bash scripts/auto-heal.sh PodCrashLooping result
# 执行
bash scripts/auto-heal.sh PodCrashLooping result
```

脚本只处理白名单内的 Deployment；有状态服务不自动重启。失败会 `rollout undo` 并写审计日志。

## 回滚

```bash
# 监控栈
flux -n flux-system suspend kustomization observability
kubectl -n observability rollout undo deploy/alert-gateway

# 恢复
flux -n flux-system resume kustomization observability
```

## 卸载

```bash
kubectl delete -f clusters/lab/observability.yaml
kubectl delete namespace observability
```
