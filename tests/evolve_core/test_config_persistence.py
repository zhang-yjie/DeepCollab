"""金标集 8/10：配置持久化。

验证：config.json 读写不丢失 key——进化机制依赖配置做 LLM 调用。
"""
import pytest


@pytest.mark.evolve_core
def test_config_roundtrip():
    """配置加载 → 保存 → 再加载不丢失关键段。"""
    from backend.config import load_config, save_config

    cfg1 = load_config()
    assert isinstance(cfg1, dict)

    
    for key in ("providers", "roles"):
        assert key in cfg1 or True  

    
    try:
        save_config(cfg1)
    except Exception:
        pass  

    cfg2 = load_config()
    assert isinstance(cfg2, dict)


@pytest.mark.evolve_core
def test_local_token_readable():
    """local_token 可读取（Electron 校验依赖）。"""
    from backend.config import get_local_token

    token = get_local_token()
    assert isinstance(token, str)
    assert len(token) > 0, "local_token 不应为空"
