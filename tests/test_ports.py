"""test_ports.py — 14 号 §3.0 前置横切：端口层冒烟门禁。

验证 ports.py 可导入、各 Protocol 定义存在、关键实现类具备端口要求
的方法签名（结构类型兼容；后续阶段逐模块接线时扩展本文件）。
"""

import inspect

from backend.orchestration import ports
from backend.orchestration.checkpoint import CheckpointManager
from backend.orchestration.store import PipelineStore
from backend.config import load_config, save_config


def test_ports_module_importable_and_protocols_defined():
    """11 个 Protocol 全部定义（13 号 §3.2 表格为准）。"""
    expected = [
        "RoleTurnRunner",
        "ToolSchemaProvider",
        "CheckpointPort",
        "BudgetService",
        "StateStore",
        "LLMClient",
        "TextIntentClassifier",
        "MessageStore",
        "EventPublisher",
        "DelegationPort",
        "ConfigProviderPort",
    ]
    for name in expected:
        assert hasattr(ports, name), f"missing Protocol {name}"


def test_protocols_are_protocol():
    """Protocol 类本身满足 typing.Protocol（可作运行时 isinstance 基准）。"""
    assert issubclass(ports.StateStore, ports.Protocol) or hasattr(ports.StateStore, "__protocol_attrs__")


def test_pipeline_store_satisfies_state_store():
    """PipelineStore 具备 StateStore 端口方法（load/save）。"""
    assert callable(getattr(PipelineStore, "load", None))
    assert callable(getattr(PipelineStore, "save", None))


def test_checkpoint_manager_satisfies_checkpoint_port():
    """CheckpointManager 具备 CheckpointPort 端口方法（finish 等）。"""
    assert callable(getattr(CheckpointManager, "finish", None))
    assert callable(getattr(CheckpointManager, "write_meta", None))


def test_config_provider_port_matches():
    """config 模块 load_config/save_config 满足 ConfigProviderPort 签名。"""
    assert callable(load_config) and callable(save_config)
    sig_load = inspect.signature(load_config)
    assert len(sig_load.parameters) == 0  


def test_role_turn_runner_signature():
    """role_runner.run_role_turn 满足 RoleTurnRunner 的 async 方法签名（rc 含 role）。"""
    from backend.orchestration.role_runner import run_role_turn

    assert inspect.iscoroutinefunction(run_role_turn)
    params = inspect.signature(run_role_turn).parameters
    
    for required in ("state", "ctx", "rc", "llm_messages", "tools"):
        assert required in params, f"run_role_turn 缺参数 {required}"
