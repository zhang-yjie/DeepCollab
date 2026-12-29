import asyncio
import tempfile
from types import SimpleNamespace

import backend.orchestration.role_runner as role_runner
from backend.core.context import reset_turn_state
from backend.orchestration.fsm import FsmContext, _finish_turn
from backend.orchestration.state import PipelineState


class _ScriptedLLM:
    def __init__(self, scripts):
        self._scripts = list(scripts)
        self.calls = 0

    async def stream_chat_with_tools(self, **kwargs):
        index = self.calls if self.calls < len(self._scripts) else len(self._scripts) - 1
        self.calls += 1
        for item in self._scripts[index]:
            yield item


def _run_turn(scripts, tools):
    async def _inner():
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = SimpleNamespace(
                websocket=None,
                conv_id="conv-stream-int",
                llm_manager=_ScriptedLLM(scripts),
                memory=SimpleNamespace(data_dir=tmpdir),
                config={},
                workspace=tmpdir,
                project_info={},
                reasoning_effort="",
                steer_force_done=False,
            )
            rc = SimpleNamespace(
                role="main",
                model="test-model",
                api_key="test-key",
                base_url="http://127.0.0.1",
                api_format="chat_completions",
                provider_id="",
                reasoning_effort="",
            )
            state = PipelineState(conv_id="conv-stream-int")
            return await role_runner.run_role_turn(
                state, ctx, rc, [{"role": "user", "content": "开始"}], tools,
            )
    return asyncio.run(_inner())


def test_stream_error_marks_result_stream_interrupted():
    scripts = [[
        ("content", "半截正文"),
        ("stream_error", "upstream reset"),
        ("finish_reason", "stop"),
    ]]
    result = _run_turn(scripts, [])
    assert result.get("stream_interrupted") is True
    assert "流输出中断" in result["text"]


def test_normal_turn_has_no_stream_interrupted_flag():
    scripts = [[("content", "正常回答"), ("finish_reason", "stop")]]
    result = _run_turn(scripts, [])
    assert "stream_interrupted" not in result


def test_finish_turn_stream_interrupted_persists_interrupted(tmp_path):
    reset_turn_state()
    saved = {}

    class FakeMemory:
        data_dir = str(tmp_path)

        def add_message(self, conv_id, role, content, **kw):
            saved.update(conv_id=conv_id, role=role, content=content, kw=kw)
            return 1

    sent = []

    class FakeWS:
        async def send_json(self, payload):
            sent.append(payload)

    state = SimpleNamespace(
        conv_id="c-stream-int", mode="solo", cost_total=0.0, tokens_by_role={},
        anchor_stats={}, plan_review_verdicts=[], deliver_review_verdicts=[],
        test_list=None, deliverables=[], _turn_t0=None,
    )
    ctx = FsmContext(websocket=FakeWS(), memory=FakeMemory(), llm_manager=None, config={}, conv_id="c-stream-int")
    asyncio.run(_finish_turn(state, ctx, {
        "text": "半截回复\n\n流输出中断，请稍后重试",
        "reasoning": "",
        "stream_interrupted": True,
    }))
    assert saved["kw"].get("msg_type") == "interrupted"
    done = next(p for p in sent if p.get("type") == "done")
    assert done.get("interrupted") is True
    reset_turn_state()


def test_finish_turn_normal_turn_keeps_normal(tmp_path):
    reset_turn_state()
    saved = {}

    class FakeMemory:
        data_dir = str(tmp_path)

        def add_message(self, conv_id, role, content, **kw):
            saved.update(conv_id=conv_id, role=role, content=content, kw=kw)
            return 1

    sent = []

    class FakeWS:
        async def send_json(self, payload):
            sent.append(payload)

    state = SimpleNamespace(
        conv_id="c-normal", mode="solo", cost_total=0.0, tokens_by_role={},
        anchor_stats={}, plan_review_verdicts=[], deliver_review_verdicts=[],
        test_list=None, deliverables=[], _turn_t0=None,
    )
    ctx = FsmContext(websocket=FakeWS(), memory=FakeMemory(), llm_manager=None, config={}, conv_id="c-normal")
    asyncio.run(_finish_turn(state, ctx, {"text": "正常回答", "reasoning": ""}))
    assert saved["kw"].get("msg_type") == "normal"
    done = next(p for p in sent if p.get("type") == "done")
    assert done.get("interrupted") is False
    reset_turn_state()
