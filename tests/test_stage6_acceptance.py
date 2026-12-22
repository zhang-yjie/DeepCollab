"""test_stage6_acceptance.py — 14 号 §3.4 阶段 6 验收（12 号 T1/T2/T7/T8 + A8）。

覆盖：FlowRegistry（注册表 + 回退默认）/FlowValidator（校验）/ShapeRegistry/
ToolTierClassifier（分级）/RiskGate（守卫）/CredentialResolver（${VAR} 解析
fail-open + llm.providers 接线）。
"""

import os




from backend.config.providers import CredentialResolver, mask_api_key, is_masked_key
from backend.llm.providers import resolve_provider_credentials





def test_resolver_env_var(monkeypatch):
    monkeypatch.setenv("MY_TEST_KEY_ABC", "sk-test-123")
    r = CredentialResolver()
    assert r.resolve("${MY_TEST_KEY_ABC}") == "sk-test-123"
    assert r.resolve("plain-key") == "plain-key"
    assert r.resolve("") == ""


def test_resolver_missing_env_fail_open(monkeypatch):
    monkeypatch.delenv("NO_SUCH_VAR_XYZ", raising=False)
    r = CredentialResolver()
    assert r.resolve("${NO_SUCH_VAR_XYZ}") == ""  
    assert r.resolve(None) == ""


def test_resolver_cache_and_invalidate(monkeypatch):
    monkeypatch.setenv("CACHE_KEY_1", "v1")
    r = CredentialResolver()
    assert r.resolve("${CACHE_KEY_1}") == "v1"
    monkeypatch.setenv("CACHE_KEY_1", "v2")
    assert r.resolve("${CACHE_KEY_1}") == "v1"      
    assert r.resolve("${CACHE_KEY_1}", resolve_now=True) == "v2"  
    r.invalidate()
    assert r.resolve("${CACHE_KEY_1}") == "v2"      


def test_resolver_providers_batch(monkeypatch):
    monkeypatch.setenv("BATCH_KEY", "bk")
    r = CredentialResolver()
    out = r.resolve_providers([{"id": "p1", "api_key": "${BATCH_KEY}"},
                               {"id": "p2", "api_key": "plain"}])
    assert out[0]["api_key"] == "bk" and out[1]["api_key"] == "plain"


def test_llm_providers_resolve_env_var(monkeypatch):
    """A8 接线：llm.providers 取 api_key 时 ${VAR} 占位被解析。"""
    from backend.llm.providers import _BUILTIN_PROVIDERS
    monkeypatch.setenv("DEEPSEEK_TEST_VAR", "sk-from-env")
    provider = {"id": "env-prov", "model": "m", "api_key": "${DEEPSEEK_TEST_VAR}",
                "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}
    model, api_key, base_url, _fmt = resolve_provider_credentials(
        [provider], "env-prov", "m", "", "", "")
    assert api_key == "sk-from-env"
    assert model == "m"


def test_mask_consistent_with_config_authority():
    """掩码实现与 config/__init__.py 权威一致。"""
    from backend.config import mask_api_key as auth_mask, is_masked_key as auth_ismask
    assert mask_api_key("sk-abcdefghijklmnop") == auth_mask("sk-abcdefghijklmnop")
    assert is_masked_key(mask_api_key("sk-abcdefghijklmnop"))
    assert not is_masked_key("sk-abcdefghijklmnop")
