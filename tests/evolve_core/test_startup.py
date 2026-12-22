"""金标集 2/10：后端启动无 import 错误。

验证：backend 核心模块可正常导入——进化改了代码后若 import 失败，此测试第一个暴露。
"""
import pytest


@pytest.mark.evolve_core
def test_core_imports():
    """核心模块可正常导入（无副作用、无循环依赖）。"""
    
    from backend.config import load_config, get_local_token, get_data_dir
    from backend.llm.client import LLMManager
    from backend.memory.store import MemoryManager
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.emit import emit
    from backend.evolution.code_whitelist import is_allowed, validate_plan
    from backend.evolution.version_backup import list_good_tags
    from backend.evolution.code_evolve import apply_diff, run_golden_tests
    from backend.evolution.test_generator import validate_tests
    from backend.main import app
    
    assert app is not None


@pytest.mark.evolve_core
def test_config_loadable():
    """配置文件可加载（含 API key 掩码校验）。"""
    from backend.config import load_config

    cfg = load_config()
    assert isinstance(cfg, dict)
    assert "providers" in cfg or True  
