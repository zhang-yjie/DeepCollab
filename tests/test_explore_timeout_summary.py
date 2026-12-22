# -*- coding: utf-8 -*-
"""机制单测：预算耗尽直出契约总结（FakeLLM/FakeWs，无真实 LLM 调用）。"""

import asyncio
import json
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


_CFG = {
    "permission_mode": "ask",
    "roles": {
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek",
        "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1",
        "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300},
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:

    def __init__(self, payload=""):
        self.payload = payload
        self.calls = 0

    async def stream_chat_with_tools(self, messages=None, tools=None, model=None,
                                     api_key=None, base_url=None,
                                     api_format="chat_completions",
                                     cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        if tools:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "file_read",
                    "arguments": json.dumps({"path": "__nope__.txt"}),
                },
            }])
            yield ("usage", usage)
            return
        yield ("content", str(self.payload))
        yield ("usage", usage)


def _env(llm, cfg=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_exsumm_")
    ws = FakeWs()
    set_request_context(
        ws=ws,
        llm_manager=llm,
        memory=MemoryManager(data_dir=tmp),
        config=json.loads(json.dumps(cfg or _CFG)),
        parent_conv_id="main",
        workspace=tmp,
    )
    return ws


_EXPLORE_CONTRACT = (
    '{"status": "completed|partial|failed|blocked", '
    '"summary": "s", '
    '"findings": [{"claim": "c", "confidence": "high"}], '
    '"open_questions": ["q"], '
    '"evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}], '
    '"errors": []}'
)


def test_budget_summary_sealed_keeps_extension(monkeypatch, tmp_path):
    from backend.tools.semantic_tasks import _extract_contract

    payload = json.dumps({
        "status": "partial",
        "summary": "halfway",
        "findings": [{
            "claim": "c1",
            "confidence": "high",
            "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}],
        }],
        "open_questions": ["q1"],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    })
    r = _run(monkeypatch, tmp_path, payload)
    assert r.data.get("status") == "extension_request"
    assert r.data.get("extension_status") == "partial"
    assert r.data.get("resumable") is True
    env = _extract_contract("explore", r.data.get("result") or "")
    assert env is not None
    assert env["status"] == "partial"
    assert env["findings"]


def _run(monkeypatch, tmp_path, payload, contract=_EXPLORE_CONTRACT, cfg=None):
    from backend.tools.subtask_tool import SubtaskTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    _env(FakeLLM(payload=payload), cfg=cfg)
    return asyncio.run(SubtaskTool().execute(
        role="worker",
        goal="explore question",
        output_contract=contract,
        contract_keys=["status", "summary", "evidence", "errors"],
        timeout_s=0.02,
    ))


def test_invalid_summary_falls_back_to_extension(monkeypatch, tmp_path):
    r = _run(monkeypatch, tmp_path, "no json here at all")
    assert r.data.get("status") == "extension_request"
    assert r.data.get("resumable") is True


def test_envelope_contract_still_extension(monkeypatch, tmp_path):
    r = _run(monkeypatch, tmp_path, "", contract=_ENVELOPE_CONTRACT)
    assert r.data.get("status") == "extension_request"


def test_seal_downgrades_completed_without_findings():
    from backend.tools.subtask_tool import _seal_summary_finalized

    need = ("status", "summary", "evidence", "errors")
    blank = json.dumps({
        "status": "completed",
        "summary": "s",
        "findings": [],
        "evidence": [{"kind": "file", "detail": "d", "source": "x"}],
        "errors": [],
    })
    sealed = json.loads(_seal_summary_finalized(
        blank, require_keys=need, requires_findings=True))
    assert sealed["status"] == "partial"


def test_seal_keeps_consistent_completed():
    from backend.tools.subtask_tool import _seal_summary_finalized

    need = ("status", "summary", "evidence", "errors")
    good = json.dumps({
        "status": "completed",
        "summary": "s",
        "findings": [{"claim": "c"}],
        "evidence": [{"kind": "file", "detail": "d", "source": "x"}],
        "errors": [],
    })
    kept = json.loads(_seal_summary_finalized(
        good, require_keys=need, requires_findings=True))
    assert kept["status"] == "completed"


def test_pick_status_json_prefers_status_object():
    from backend.tools.subtask_tool import _pick_status_json

    text = 'head {"note": 1} tail {"status": "partial", "summary": "s"}'
    data = _pick_status_json(text)
    assert data is not None
    assert data["status"] == "partial"


def test_seal_degrades_completed_without_evidence():
    from backend.tools.subtask_tool import _seal_summary_finalized

    need = ("status", "summary", "evidence", "errors")
    no_proof = json.dumps({
        "status": "completed",
        "summary": "s",
        "findings": [{"claim": "c"}],
        "evidence": [],
        "errors": [],
    })
    sealed = json.loads(_seal_summary_finalized(no_proof, require_keys=need))
    assert sealed["status"] == "partial"


def test_completed_summary_skips_extension(monkeypatch, tmp_path):
    payload = json.dumps({
        "status": "completed",
        "summary": "done",
        "findings": [{
            "claim": "c1",
            "confidence": "high",
            "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}],
        }],
        "open_questions": [],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    })
    r = _run(monkeypatch, tmp_path, payload)
    assert r.data.get("status") != "extension_request"
    assert '"completed"' in (r.data.get("result") or "")


def test_resume_limit_skips_extension(monkeypatch, tmp_path):
    cfg = json.loads(json.dumps(_CFG))
    cfg["guards"]["subtask_resume_max"] = 0
    payload = json.dumps({
        "status": "partial",
        "summary": "halfway",
        "findings": [{"claim": "c1", "confidence": "high",
                      "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}]}],
        "open_questions": ["q1"],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": ["未查完"],
    })
    r = _run(monkeypatch, tmp_path, payload, cfg=cfg)
    assert r.data.get("status") != "extension_request"
    assert r.data.get("resumable") is False
    assert r.data.get("resume_reason") == "resume_limit_reached"


def test_turnin_resume_extension_contract():
    from backend.core.context import config_var
    from backend.tools.subtask_tool import _turnin_resume_extension

    _tok = config_var.set(json.loads(json.dumps(_CFG)))
    try:
        sealed = json.dumps({"status": "partial", "summary": "halfway", "errors": ["未查完 git log"]})
        ext = _turnin_resume_extension(sealed, 0, "时间", 300.0)
        assert ext["status"] == "partial"
        assert ext["estimate_s"] == 150
        assert "未查完 git log" in ext["reason"]
        assert _turnin_resume_extension(
            json.dumps({"status": "completed", "summary": "s"}), 0, "时间", 10.0) is None
        assert _turnin_resume_extension("", 0, "时间", 10.0) is None
        assert _turnin_resume_extension("not json", 0, "时间", 10.0) is None
    finally:
        config_var.reset(_tok)


def test_explore_prefers_findings_object():
    from backend.tools.semantic_tasks import _PREFERRED_KEYS

    assert "findings" in _PREFERRED_KEYS["explore"]


def test_head_json_without_findings_is_skipped():
    from backend.tools.semantic_tasks import _extract_contract

    head = json.dumps({
        "status": "partial",
        "summary": "头段即兴分析",
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    })
    tail = json.dumps({
        "status": "partial",
        "summary": "真实交卷",
        "findings": [{"claim": "c1", "confidence": "high",
                      "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}]}],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": [],
    })
    env = _extract_contract("explore", head + "\n" + tail)
    assert env is not None
    assert env["findings"] and env["findings"][0]["claim"] == "c1"


def test_task_tool_result_carries_resume_metadata():
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import _task_tool_result

    body = json.dumps({
        "status": "partial",
        "summary": "half",
        "findings": [{"claim": "c1", "confidence": "high",
                      "evidence": [{"path": "a.py", "lines": "1", "detail": "d"}]}],
        "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
        "errors": ["未查完"],
    })
    out = _task_tool_result("explore", "worker", ToolResult(
        success=True,
        data={"result": body, "task_id": "t1", "resumable": True,
              "resume_reason": "contract:partial", "resume_count": 1},
        message="ok",
    ))
    assert out.success is False
    assert out.data["execution"]["resumable"] is True
    assert out.data["execution"]["resume_count"] == 1
    assert "可带 resume" in out.message


_ENVELOPE_CONTRACT = (
    '{"status": "completed|partial|failed|blocked", '
    '"summary": "s", '
    '"evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}], '
    '"errors": []}'
)
