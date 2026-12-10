#!/usr/bin/env bash
# 构建 alert-gateway 镜像并导入每个 K3s 节点的 containerd。
# 本 lab 没有镜像仓库；生产应改成 docker push + imagePullSecrets。
set -euo pipefail

IMAGE="${IMAGE:-registry.local/devops/alert-gateway:v2}"
NODES="${NODES:-192.168.159.131 192.168.159.132}"
KEY="${KEY:-$HOME/.ssh/devops_lab}"
SSH_USER="${SSH_USER:-ubuntu}"

cd "$(dirname "$0")/../alert-gateway-py"

echo "==> build $IMAGE"
docker build -t "$IMAGE" .

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "==> save"
docker save -o "$tmp/gateway.tar" "$IMAGE"

for ip in $NODES; do
  echo "==> import on $ip"
  scp -q -i "$KEY" -o StrictHostKeyChecking=accept-new "$tmp/gateway.tar" "$SSH_USER@$ip:/tmp/gateway.tar"
  ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "$SSH_USER@$ip" \
    'sudo -n k3s ctr images import /tmp/gateway.tar && rm -f /tmp/gateway.tar'
done

echo "==> done: $IMAGE on $NODES"
