"""opencode-go 内置供应商放行与请求头适配测试。"""

import json
import os

from backend.config import load_config, save_config
from backend.config import _prune_removed_builtin_providers
from backend.llm.providers import get_builtin_providers
from backend.llm.pricing import MODEL_PRICING


def _find(providers, pid):
    return next((p for p in providers if p.get("id") == pid), None)


def test_builtin_opencode_go_preset():
    providers = get_builtin_providers()
    go = _find(providers, "opencode-go")
    assert go is not None
    assert go["builtin"] is True
    assert go["base_url"] == "https://opencode.ai/zen/go/v1"
    assert go["api_format"] == "chat_completions"
    assert go["api_key"] == ""
    names = [m["name"] for m in go["models"]]
    assert names == [
        "deepseek-v4-flash",
        "deepseek-v4-pro",
        "glm-5.2",
        "glm-5.1",
    ]
    assert _find(providers, "opencode-zen") is None
    for name in names:
        assert name in MODEL_PRICING, name


def test_prune_keeps_opencode_go():
    cfg = {
        "providers": [
            {"id": "opencode-go", "builtin": True},
            {"id": "glm", "builtin": True},
            {"id": "opencode-zen", "builtin": True},
        ],
        "roles": {
            "main": {"provider_id": "opencode-zen", "model": "deepseek-v4-flash-free"},
            "worker": {"provider_id": "glm", "model": "glm-5.3"},
            "subtask": {"provider_id": "opencode-go", "model": "mimo-v2.5"},
        },
    }
    _prune_removed_builtin_providers(cfg)
    assert [p["id"] for p in cfg["providers"]] == ["opencode-go"]
    assert cfg["roles"]["main"]["provider_id"] == "deepseek"
    assert cfg["roles"]["main"]["model"] == "deepseek-v4-flash"
    assert cfg["roles"]["worker"]["provider_id"] == "deepseek"
    assert cfg["roles"]["subtask"] == {"provider_id": "opencode-go", "model": "mimo-v2.5"}


def test_load_and_save_config_restores_opencode_go(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    os.makedirs(str(tmp_path), exist_ok=True)
    legacy = {
        "providers": [
            {
                "id": "deepseek",
                "name": "DeepSeek",
                "builtin": True,
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "k-ds",
                "api_format": "chat_completions",
                "models": [{"name": "deepseek-v4-flash", "label": "DeepSeek V4 Flash"}],
            }
        ],
        "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    }
    from backend.config import get_config_file

    with open(get_config_file(), "w", encoding="utf-8") as f:
        json.dump(legacy, f, ensure_ascii=False)

    cfg = load_config()
    go = _find(cfg["providers"], "opencode-go")
    assert go is not None
    assert go["base_url"] == "https://opencode.ai/zen/go/v1"
    assert go["api_key"] == ""
    assert [p["id"] for p in cfg["providers"]][0] == "deepseek"
    assert _find(cfg["providers"], "deepseek")["api_key"] == "k-ds"
    assert cfg["roles"]["main"]["provider_id"] == "deepseek"
    assert cfg["roles"]["main"]["model"] == "deepseek-v4-flash"

    cfg["providers"] = [p for p in cfg["providers"] if p["id"] != "opencode-zen"]
    save_config(cfg)
    with open(get_config_file(), encoding="utf-8") as f:
        on_disk = json.load(f)
    assert _find(on_disk["providers"], "opencode-go") is not None
    assert _find(on_disk["providers"], "opencode-zen") is None
    assert _find(on_disk["providers"], "deepseek")["api_key"] == "k-ds"
