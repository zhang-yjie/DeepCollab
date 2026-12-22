# -*- coding: utf-8 -*-
"""tests/conftest.py — P2-6（评审记录 02）：测试基建集中化。

此前 _CFG 逐字复制 16 份、FakeWs/_make_env 每文件一份（评审 P2-6）——
现集中为共享 fixture / 辅助，测试文件按需 import：
    from conftest import _CFG, FakeWs, make_env, run_turn
或直接用 pytest fixture（cfg / fake_ws / env）。
"""
import asyncio
import os
import sys
import tempfile

import pytest


BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


_CFG = {
    
    
    "permission_mode": "auto",
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25},
    "checkpoint": {"enabled": True, "auto_resume": False, "max_age_hours": 24, "journal_max_bytes": 1048576},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
}


class FakeWs:
    """记录 sent 事件的假 WS（测试环境无真实连接）。"""

    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        
        
        await asyncio.Event().wait()


def make_env(tmp):
    """内存 store 环境：返回 (MemoryManager, PipelineStore, FakeWs)。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st, FakeWs()


def api_headers():
    """本地令牌请求头（Electron-only 校验适配）。

    后端 /api/* 现校验 X-Local-Token（backend/main.py local_token_guard，等于
    get_local_token()），TestClient 直连必须携带；真实桌面端由 Electron 主进程
    webRequest 注入，前端代码不关心。
    """
    from backend.config import get_local_token

    return {"X-Local-Token": get_local_token()}




@pytest.fixture
def cfg():
    return dict(_CFG)


@pytest.fixture
def fake_ws():
    return FakeWs()


@pytest.fixture
def env():
    """独立临时 data_dir 的 (MemoryManager, PipelineStore, FakeWs, tmp_path)。"""
    tmp = tempfile.mkdtemp(prefix="dc_cfg_")
    mm, st, ws = make_env(tmp)
    return mm, st, ws, tmp




@pytest.fixture(autouse=True)
def _isolate_default_global_memory(monkeypatch, tmp_path):
    """默认全局记忆路径重定向到临时文件：测试不受开发机 ~/.deepcollab/memory/global.md 影响。"""
    import backend.memory.files as files_mod

    isolated = tmp_path / "isolated_global_memory.md"
    monkeypatch.setattr(files_mod, "_default_global_memory_path", lambda: str(isolated))


pytest_plugins = []
