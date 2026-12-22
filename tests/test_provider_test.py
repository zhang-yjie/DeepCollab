# -*- coding: utf-8 -*-
"""测试连接接口 /api/providers/test（deep-agent 交互「测试连接」按钮的后端支撑）。

覆盖错误分支；不发真实 API 请求（base_url 指向本地无效端口快速失败）。
Electron-only 校验：TestClient 需携带 X-Local-Token（conftest.api_headers）。
"""
from fastapi.testclient import TestClient
from conftest import api_headers

import backend.main as main_mod


def _client() -> TestClient:
    return TestClient(main_mod.app, headers=api_headers())


def test_missing_id():
    r = _client().post("/api/providers/test", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_unknown_provider():
    r = _client().post("/api/providers/test", json={"id": "ghost-xyz"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "API 地址" in data["error"]


def test_unsaved_custom_provider_uses_body_params():
    r = _client().post(
        "/api/providers/test",
        json={"id": "custom-unsaved", "base_url": "http://127.0.0.1:1", "api_key": "sk-x", "model": "x"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "不存在" not in data.get("error", "")
    assert data.get("error")


def test_invalid_endpoint_returns_error():
    """base_url 指向本地无效端口 → 连接失败快速返回，不碰真实 API。"""
    r = _client().post(
        "/api/providers/test",
        json={"id": "deepseek", "base_url": "http://127.0.0.1:1", "api_key": "sk-invalid", "model": "x"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert data.get("error")


def test_masked_key_falls_back_to_stored_and_fails_fast():
    """掩码 key（****xxxx）→ 回落库中真实 key；base_url 无效端口 → 失败快速返回。"""
    r = _client().post(
        "/api/providers/test",
        json={"id": "deepseek", "base_url": "http://127.0.0.1:1", "api_key": "****abcd", "model": "x"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert data.get("error")





def test_sync_missing_base_url():
    r = _client().post("/api/providers/sync-models", json={"api_key": "sk-x", "base_url": ""})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "API 地址" in data["error"]


def test_sync_missing_key():
    r = _client().post("/api/providers/sync-models", json={"api_key": "", "base_url": "http://127.0.0.1:1"})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "API Key" in data["error"]


def test_sync_invalid_endpoint_returns_error():
    """base_url 指向本地无效端口 → 快速失败，不碰真实网络。"""
    r = _client().post(
        "/api/providers/sync-models",
        json={"api_key": "sk-invalid", "base_url": "http://127.0.0.1:1", "free_only": True},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert data.get("error")
