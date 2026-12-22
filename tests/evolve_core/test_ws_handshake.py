"""金标集 7/10：WebSocket 基础连通。

验证：WS 握手 + X-Local-Token 认证（单测环境 FakeWs 直通，仅验证无 crash）。
"""
import pytest
from conftest import FakeWs


@pytest.mark.evolve_core
def test_ws_accept_fake():
    """FakeWs 可正常使用（无 crash）。"""
    ws = FakeWs()
    assert ws is not None
    assert hasattr(ws, "send_json")
    assert hasattr(ws, "receive_json")


@pytest.mark.evolve_core
def test_ws_emit_no_crash():
    """emit() 对 FakeWs 无异常。"""
    import asyncio
    from backend.orchestration.emit import emit

    async def _run():
        ws = FakeWs()
        await emit(ws, {"type": "test_event", "data": "hello"})
        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "test_event"

    asyncio.run(_run())
