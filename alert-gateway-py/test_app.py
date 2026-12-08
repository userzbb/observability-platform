import json
import os

import pytest

import app as gateway


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    gateway.DEDUP = gateway.TTLSet(300)
    for k in gateway.COUNTERS:
        gateway.COUNTERS[k] = 0
    monkeypatch.setenv("DRY_RUN", "1")
    monkeypatch.setenv("DINGTALK_WEBHOOK", "https://example.invalid/robot")
    yield


@pytest.fixture()
def client():
    gateway.app.config.update(TESTING=True)
    with gateway.app.test_client() as c:
        yield c


def payload(*alerts):
    return {"version": "4", "alerts": list(alerts)}


def alert(fingerprint="fp1", status="firing", name="HighCPU", severity="critical"):
    return {
        "status": status,
        "fingerprint": fingerprint,
        "labels": {"alertname": name, "severity": severity, "instance": "node-1:9100"},
        "annotations": {"summary": "CPU 超过 85%", "description": "持续 5 分钟"},
        "startsAt": "2026-12-07T10:00:00Z",
    }


def test_rejects_bad_payload(client):
    assert client.post("/webhook", json={"foo": 1}).status_code == 400
    assert client.post("/webhook", json={"alerts": []}).status_code == 400
    assert client.post("/webhook", data="not json").status_code == 400


def test_render_contains_alert_and_severity(client):
    resp = client.post("/webhook", json=payload(alert()))
    assert resp.status_code == 202
    title, text = gateway.render([alert()])
    assert "CRITICAL" in title
    assert "HighCPU" in text and "node-1:9100" in text


def test_dedup_same_fingerprint(client):
    body = payload(alert())
    assert client.post("/webhook", json=body).status_code == 202
    second = client.post("/webhook", json=body)
    assert second.status_code == 202
    assert second.get_json()["deduped"] == 1


def test_sign_is_stable():
    a = gateway.sign("secret", 1700000000000)
    b = gateway.sign("secret", 1700000000000)
    assert a == b
    assert a != gateway.sign("secret", 1700000000001)


def test_metrics_exposes_counters(client):
    client.post("/webhook", json=payload(alert()))
    body = client.get("/metrics").get_data(as_text=True)
    assert "alert_gateway_received_total 1" in body
    assert "alert_gateway_sent_total 1" in body


def test_readyz_requires_webhook(client, monkeypatch):
    monkeypatch.delenv("DINGTALK_WEBHOOK")
    monkeypatch.delenv("DRY_RUN")
    assert client.get("/readyz").status_code == 503
