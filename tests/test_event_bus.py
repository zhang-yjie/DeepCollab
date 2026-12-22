"""test_event_bus.py — 14 号 §3.0 前置横切：EventBus 观察者 + emit 接入。

覆盖：类型订阅 / 全量订阅 / 退订 / 异步 handler / 异常隔离 / emit 发布
接入总线（ws=None 只旁路不发送）。
"""

import asyncio
import sys

from backend.orchestration.event_bus import EventBus, event_bus



emit_module = sys.modules["backend.orchestration.emit"]
from backend.orchestration.emit import emit  # noqa: E402
import backend.orchestration.subscribers as subscribers  # noqa: E402


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


def test_subscribe_by_type_receives_matching_events():
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe("done", lambda p: seen.append(p["type"]))
    asyncio.run(bus.publish({"type": "done"}))
    asyncio.run(bus.publish({"type": "token"}))
    assert seen == ["done"]


def test_subscribe_all_receives_every_event():
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe_all(lambda p: seen.append(p["type"]))
    asyncio.run(bus.publish({"type": "done"}))
    asyncio.run(bus.publish({"type": "token"}))
    assert seen == ["done", "token"]


def test_unsubscribe_stops_delivery():
    bus = EventBus()
    seen: list[str] = []
    h = lambda p: seen.append(p["type"])  # noqa: E731
    bus.subscribe("done", h)
    bus.subscribe_all(h)
    bus.unsubscribe("done", h)
    bus.unsubscribe_all(h)
    asyncio.run(bus.publish({"type": "done"}))
    assert seen == []


def test_publish_isolates_handler_exceptions():
    bus = EventBus()
    seen: list[str] = []

    def bad(_p: dict) -> None:
        raise RuntimeError("boom")

    def good(p: dict) -> None:
        seen.append(p["type"])

    bus.subscribe_all(bad)
    bus.subscribe_all(good)
    
    asyncio.run(bus.publish({"type": "done"}))
    assert seen == ["done"]


def test_async_handler_awaited():
    bus = EventBus()
    seen: list[str] = []

    async def h(p: dict) -> None:
        await asyncio.sleep(0)
        seen.append(p["type"])

    bus.subscribe_all(h)
    asyncio.run(bus.publish({"type": "done"}))
    assert seen == ["done"]


def test_emit_publishes_to_bus_and_skips_send_when_ws_none(monkeypatch):
    """emit 接入总线：ws=None 时只旁路不发送；订阅者收到事件。"""
    monkeypatch.setattr(subscribers, "trace_enabled", lambda: False)
    monkeypatch.setattr(emit_module, "count_event", lambda *a, **k: None)
    monkeypatch.setattr(emit_module, "count_mode", lambda *a, **k: None)
    seen: list[str] = []
    handler = lambda p: seen.append(p.get("type"))  # noqa: E731
    event_bus.subscribe("test_evt", handler)
    try:
        asyncio.run(emit(None, {"type": "test_evt", "conversation_id": "c1"}))
    finally:
        event_bus.unsubscribe("test_evt", handler)
    assert seen == ["test_evt"]


def test_emit_sends_to_ws_and_publishes(monkeypatch):
    """emit 带 ws：正常发送 + 订阅者收到；断线异常语义由既有测试覆盖。"""
    monkeypatch.setattr(subscribers, "trace_enabled", lambda: False)
    monkeypatch.setattr(emit_module, "count_event", lambda *a, **k: None)
    monkeypatch.setattr(emit_module, "count_mode", lambda *a, **k: None)
    ws = FakeWs()
    seen: list[str] = []
    handler = lambda p: seen.append(p.get("type"))  # noqa: E731
    event_bus.subscribe_all(handler)
    try:
        asyncio.run(emit(ws, {"type": "done"}))
    finally:
        event_bus.unsubscribe_all(handler)
    assert ws.sent and ws.sent[0]["type"] == "done"
    assert "done" in seen
