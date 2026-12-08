#!/usr/bin/env bash
# 轻量自愈：只对白名单内的 Deployment 执行 rollout restart，失败自动回滚。
# 用法：./auto-heal.sh <alertname> <deployment>
# 退出码：0 成功/跳过，1 参数错误，2 前置检查失败，3 重启失败已回滚
set -euo pipefail

ALERT_NAME="${1:-}"
TARGET="${2:-}"

NAMESPACE="${NAMESPACE:-voting}"
ALLOWED_ALERTS=("PodCrashLooping" "PodNotReady" "ResultServiceDown")
ALLOWED_TARGETS=("vote" "result")
LOCK_FILE="${LOCK_FILE:-/tmp/auto-heal.lock}"
AUDIT_LOG="${AUDIT_LOG:-/var/log/auto-heal.log}"
DRY_RUN="${DRY_RUN:-0}"
TIMEOUT="${TIMEOUT:-120s}"

log() {
  local line
  line="$(date -Is) level=$1 alert=${ALERT_NAME:-none} target=${TARGET:-none} msg=$2"
  printf '%s\n' "$line" | tee -a "$AUDIT_LOG" >&2
}

contains() {
  local needle="$1"; shift
  local item
  for item in "$@"; do
    [[ "$item" == "$needle" ]] && return 0
  done
  return 1
}

if [[ -z "$ALERT_NAME" || -z "$TARGET" ]]; then
  echo "usage: $0 <alertname> <deployment>" >&2
  exit 1
fi

# 1. 告警与目标双白名单：宁可不动，也不要误重启
if ! contains "$ALERT_NAME" "${ALLOWED_ALERTS[@]}"; then
  log INFO "alert not whitelisted, skip"
  exit 0
fi
if ! contains "$TARGET" "${ALLOWED_TARGETS[@]}"; then
  log WARN "target not whitelisted, skip"
  exit 0
fi

# 2. 同一时间只允许一个自愈动作
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log WARN "another heal in progress, skip"
  exit 0
fi

if ! kubectl -n "$NAMESPACE" get deploy "$TARGET" >/dev/null 2>&1; then
  log ERROR "deployment $NAMESPACE/$TARGET not found"
  exit 2
fi

# 3. 前置检查：不是“Pod 不存在就重启”，而是“确认真的不健康”
desired="$(kubectl -n "$NAMESPACE" get deploy "$TARGET" -o jsonpath='{.spec.replicas}')"
ready="$(kubectl -n "$NAMESPACE" get deploy "$TARGET" -o jsonpath='{.status.availableReplicas}')"
ready="${ready:-0}"
log INFO "precheck desired=${desired} ready=${ready}"

if [[ "$ready" -ge "$desired" && "$desired" -gt 0 ]]; then
  log INFO "deployment healthy, no action"
  exit 0
fi

if [[ "$DRY_RUN" == "1" ]]; then
  log INFO "dry-run, would restart $NAMESPACE/$TARGET"
  exit 0
fi

# 4. 执行 + 校验
log INFO "restarting $NAMESPACE/$TARGET"
if kubectl -n "$NAMESPACE" rollout restart "deploy/$TARGET" &&
   kubectl -n "$NAMESPACE" rollout status "deploy/$TARGET" --timeout="$TIMEOUT"; then
  log INFO "heal succeeded"
  exit 0
fi

# 5. 失败回滚，避免反复重启扩大故障
log ERROR "heal failed, rolling back"
kubectl -n "$NAMESPACE" rollout undo "deploy/$TARGET" || true
kubectl -n "$NAMESPACE" rollout status "deploy/$TARGET" --timeout="$TIMEOUT" || true
exit 3
