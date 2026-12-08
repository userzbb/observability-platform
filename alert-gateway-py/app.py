"""Alertmanager → 钉钉/企业微信 Webhook 网关。

设计要点：
1. 只做「接收 → 去重 → 格式化 → 投递」，不查库，故障面小；
2. 去重按 fingerprint + status 做 TTL，避免 Alertmanager 的 repeat_interval 造成刷屏；
3. 下游失败返回 502，让 Alertmanager 自己重试；成功才写入去重缓存。
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.parse

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("alert-gateway")

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2, "none": 3}
COUNTERS = {"received": 0, "sent": 0, "deduped": 0, "failed": 0}
_COUNTER_LOCK = threading.Lock()


def bump(name: str, n: int = 1) -> None:
    with _COUNTER_LOCK:
        COUNTERS[name] += n


class TTLSet:
    """线程安全的 TTL 去重集合；进程内即可，多副本时接受少量重复。"""

    def __init__(self, ttl: int):
        self.ttl = ttl
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def seen(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            expired = [k for k, ts in self._seen.items() if now - ts > self.ttl]
            for k in expired:
                self._seen.pop(k, None)
            if key in self._seen:
                return True
            self._seen[key] = now
            return False


DEDUP = TTLSet(int(os.getenv("DEDUP_TTL", "300")))


def sign(secret: str, timestamp: int) -> str:
    """钉钉加签：HmacSHA256(timestamp + '\\n' + secret) → base64 → urlencode。"""
    payload = f"{timestamp}\n{secret}".encode()
    digest = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest))


def webhook_url() -> str:
    url = os.environ.get("DINGTALK_WEBHOOK", "")
    secret = os.environ.get("DINGTALK_SECRET", "")
    if not url:
        raise RuntimeError("DINGTALK_WEBHOOK is not set")
    if not secret:
        return url
    ts = int(time.time() * 1000)
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={ts}&sign={sign(secret, ts)}"


def render(alerts: list[dict]) -> tuple[str, str]:
    """把 Alertmanager 的 alerts 渲染成 Markdown；返回 (title, text)。"""
    firing = [a for a in alerts if a.get("status") == "firing"]
    resolved = [a for a in alerts if a.get("status") == "resolved"]
    worst = min(
        (a.get("labels", {}).get("severity", "none") for a in firing),
        key=lambda s: SEVERITY_ORDER.get(s, 3),
        default="none",
    )
    title = f"[{worst.upper()}] {len(firing)} 条告警触发 / {len(resolved)} 条恢复"

    lines = [f"### {title}"]
    for a in alerts:
        labels = a.get("labels", {})
        ann = a.get("annotations", {})
        flag = "🔴" if a.get("status") == "firing" else "🟢"
        lines.append(
            f"\n{flag} **{labels.get('alertname', 'unknown')}** "
            f"`{labels.get('instance', labels.get('pod', '-'))}`"
        )
        if ann.get("summary"):
            lines.append(f"> {ann['summary']}")
        if ann.get("description"):
            lines.append(ann["description"])
        if a.get("startsAt"):
            lines.append(f"- 开始时间：{a['startsAt']}")
    return title, "\n".join(lines)


def push(text: str, title: str) -> None:
    body = {"msgtype": "markdown", "markdown": {"title": title, "text": text}}
    last: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.post(webhook_url(), json=body, timeout=3)
            if resp.status_code == 200 and resp.json().get("errcode", 0) == 0:
                return
            last = RuntimeError(f"downstream status={resp.status_code} body={resp.text[:200]}")
        except (requests.RequestException, ValueError) as exc:
            last = exc
        time.sleep(0.5 * 2**attempt)
    raise RuntimeError(f"push failed after retries: {last}")


@app.post("/webhook")
def webhook():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "alerts" not in payload:
        return jsonify({"error": "expect Alertmanager JSON with alerts[]"}), 400

    alerts = payload["alerts"]
    if not isinstance(alerts, list) or not alerts:
        return jsonify({"error": "alerts must be a non-empty list"}), 400

    bump("received")
    fresh = [
        a for a in alerts
        if not DEDUP.seen(f"{a.get('fingerprint', '')}:{a.get('status', '')}")
    ]
    if not fresh:
        bump("deduped")
        return jsonify({"ok": True, "sent": 0, "deduped": len(alerts)}), 202

    title, text = render(fresh)
    if os.getenv("DRY_RUN") == "1":
        log.info(json.dumps({"dry_run": True, "title": title, "text": text}, ensure_ascii=False))
        bump("sent")
        return jsonify({"ok": True, "sent": 0, "dry_run": True}), 202

    try:
        push(text, title)
    except RuntimeError as exc:
        bump("failed")
        log.error(json.dumps({"event": "push_failed", "err": str(exc)}, ensure_ascii=False))
        # 返回 5xx，Alertmanager 会按 retry 策略重投
        return jsonify({"error": "downstream unavailable"}), 502

    bump("sent")
    log.info(json.dumps({"event": "pushed", "title": title, "count": len(fresh)}, ensure_ascii=False))
    return jsonify({"ok": True, "sent": len(fresh)}), 202


@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok"})


@app.get("/readyz")
def readyz():
    if not os.getenv("DINGTALK_WEBHOOK") and os.getenv("DRY_RUN") != "1":
        return jsonify({"status": "webhook_not_configured"}), 503
    return jsonify({"status": "ready"})


@app.get("/metrics")
def metrics():
    with _COUNTER_LOCK:
        body = "".join(
            f"# TYPE alert_gateway_{k}_total counter\nalert_gateway_{k}_total {v}\n"
            for k, v in COUNTERS.items()
        )
    return body, 200, {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
