# -*- coding: utf-8 -*-
"""角色绑定保存链路（v3.22）：PUT /api/config roles 白名单合并 + 自定义名称往返。"""
import tempfile

from fastapi.testclient import TestClient
from conftest import api_headers

import backend.main as main_mod


def _client(monkeypatch) -> TestClient:
    tmp = tempfile.mkdtemp(prefix="dc_roles_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    return TestClient(main_mod.app, headers=api_headers())


def test_roles_name_roundtrip(monkeypatch):
    """自定义角色名保存/下发往返。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"main": {"name": "黑执事"}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["name"] == "黑执事"
    
    assert roles["worker"]["name"] == "牛马"


def test_roles_binding_roundtrip(monkeypatch):
    """角色绑定（供应商/模型）保存/下发往返（此前 roles 保存链路缺失）。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"inspector": {"provider_id": "opencode-go", "model": "mimo-v2.5"}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["inspector"]["provider_id"] == "opencode-go"
    assert roles["inspector"]["model"] == "mimo-v2.5"


def test_roles_dot_roundtrip(monkeypatch):
    """一字简称（dot）保存/下发往返（v3.24 白名单补 dot——此前简称保存被丢弃）。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"worker": {"dot": "搬"}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["worker"]["dot"] == "搬"
    
    assert roles["main"]["dot"] == "大"
    
    r = c.put("/api/config", json={"roles": {"worker": {"dot": ""}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["worker"]["dot"] == "搬"


def test_roles_multimodal_roundtrip(monkeypatch):
    """多模态开关（布尔）保存/下发往返（此前白名单缺 multimodal，勾选保存被丢弃）。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"main": {"multimodal": True}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["multimodal"] is True

    r = c.put("/api/config", json={"roles": {"main": {"multimodal": False}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["multimodal"] is False


def test_roles_multimodal_non_bool_ignored(monkeypatch):
    """multimodal 非布尔值（字符串）不写入，保持默认值（角色默认 True）。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"main": {"multimodal": "true"}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["multimodal"] is True


def test_roles_multimodal_defaults_visible(monkeypatch):
    """新数据目录（无 config.json）下五个角色多模态默认全开。"""
    c = _client(monkeypatch)
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["multimodal"] is True
    assert roles["expert"]["multimodal"] is True
    assert roles["worker"]["multimodal"] is True
    assert roles["subtask"]["multimodal"] is True
    assert roles["inspector"]["multimodal"] is True


def test_roles_chinese_think_roundtrip(monkeypatch):
    """中文思考开关（布尔）保存/下发往返。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"expert": {"chinese_think": True}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["expert"]["chinese_think"] is True

    r = c.put("/api/config", json={"roles": {"expert": {"chinese_think": False}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["expert"]["chinese_think"] is False


def test_roles_chinese_think_defaults_visible(monkeypatch):
    """未落盘该字段时下发视图补齐默认：大哥/牛马/临时工开，专家/评审员关。"""
    c = _client(monkeypatch)
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["chinese_think"] is True
    assert roles["worker"]["chinese_think"] is True
    assert roles["subtask"]["chinese_think"] is True
    assert roles["expert"]["chinese_think"] is False
    assert roles["inspector"]["chinese_think"] is False


def test_roles_chinese_think_non_bool_ignored(monkeypatch):
    """chinese_think 非布尔值（字符串）不写入，保持默认值。"""
    c = _client(monkeypatch)
    r = c.put("/api/config", json={"roles": {"main": {"chinese_think": "false"}}})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert roles["main"]["chinese_think"] is True


def test_balance_no_key_returns_none(monkeypatch):
    """隔离 data_dir（无 deepseek key）→ balance=None（非 deepseek/无 key 不真调网络）。"""
    from fastapi.testclient import TestClient
    from conftest import api_headers

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_bal_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/balance")
    assert r.status_code == 200
    data = r.json()
    assert data["balance"] is None
    assert "currency" in data


def test_roles_whitelist_guards(monkeypatch):
    """非法角色 key 忽略；空 name/空 model 不覆盖；未知字段忽略。"""
    c = _client(monkeypatch)
    
    r = c.put("/api/config", json={"roles": {"main": {"name": "黑执事"}}})
    assert r.json().get("ok"), r.text
    r = c.put("/api/config", json={"roles": {
        "ghost-role": {"name": "x"},           
        "main": {"name": "", "model": "", "provider_id": "opencode-go", "hack": "1"},
    }})
    assert r.json().get("ok"), r.text
    roles = c.get("/api/config").json()["roles"]
    assert "ghost-role" not in roles
    
    assert roles["main"]["name"] == "黑执事"
    assert roles["main"]["model"] == "deepseek-v4-flash"
    assert roles["main"]["provider_id"] == "opencode-go"
    assert "hack" not in roles["main"]
