# -*- coding: utf-8 -*-
"""LLM 事实提取器测试：JSON 解析（直接/代码块/垃圾降级）+ 流式组装。"""
import asyncio
import json

import pytest

from backend.config import DEFAULT_CONFIG
from backend.memory.fact_extractor import make_llm_fact_extractor, parse_candidates


@pytest.fixture(autouse=True)
def _isolate_config_var():
    from backend.core.context import config_var

    tok = config_var.set(None)
    try:
        yield
    finally:
        config_var.reset(tok)


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks
        self.calls = []

    async def stream_chat(self, **kwargs):
        self.calls.append(kwargs)
        for c in self.chunks:
            yield c


def test_parse_direct_json():
    out = parse_candidates('[{"subject": "S1", "content": "C1", "kind": "fact", "scope": "project", "importance": 0.5}]')
    assert len(out) == 1
    assert out[0]["content"] == "C1"


def test_parse_fence_wrapped():
    out = parse_candidates('好的：\n```json\n[{"subject": "S", "content": "C", "kind": "preference", "scope": "global", "importance": 0.8}]\n```')
    assert len(out) == 1
    assert out[0]["scope"] == "global"


def test_parse_garbage_returns_empty():
    assert parse_candidates("这轮对话没有值得长期记住的内容") == []
    assert parse_candidates("") == []
    assert parse_candidates(None) == []


def test_parse_validates_candidate_fields():
    """候选字段校验：content 非空 + kind 白名单；scope 不再作为丢弃条件（落库端兜底 project）。"""
    raw = json.dumps([
        {"subject": "S1", "content": "合法", "kind": "fact", "scope": "project"},
        {"subject": "S2", "content": "   ", "kind": "fact", "scope": "project"},    # content 空白 → 丢弃
        {"subject": "S3", "content": "合法", "kind": "note", "scope": "project"},   # kind 不在白名单 → 丢弃
        {"subject": "S4", "content": "合法", "kind": "fact", "scope": "workspace"}, # scope 非法 → 保留（落库端兜底 project）
        {"subject": "S5", "content": "合法", "kind": "todo", "scope": "global"},
        {"subject": "S6", "kind": "fact", "scope": "project"},                      # 缺 content → 丢弃
        {"subject": "S7", "content": "合法", "kind": "fact"},                       # 缺 scope → 保留
    ])
    out = parse_candidates(raw)
    assert [c["subject"] for c in out] == ["S1", "S4", "S7"]
    assert all(c["kind"] in ("convention", "preference", "constraint", "fact") for c in out)
    assert out[1]["scope"] == "workspace"  # 原样保留，不在此处归一化
    assert "scope" not in out[2]


def test_extract_via_stream_chat():
    llm = FakeLLM([
        ("content", '[{"subject": "语言偏好", "content": "用户要求中文回复", "kind": "preference", "scope": "project", "importance": 0.8}]'),
    ])
    extractor = make_llm_fact_extractor(llm, {"model": "deepseek-v4-flash", "api_key": "sk-x", "base_url": "https://api.deepseek.com/v1"})
    out = asyncio.run(extractor([{"role": "user", "content": "后端用什么？"}, {"role": "assistant", "content": "用 Python"}]))
    assert len(out) == 1
    assert out[0]["kind"] == "preference"
    assert llm.calls[0]["model"] == "deepseek-v4-flash"
    assert llm.calls[0]["api_key"] == "sk-x"


def test_extract_uses_providers_key_when_top_level_empty():
    """顶层 api_key 为空 → 回退 roles.main.provider_id → providers 解析（生产配置形态）。"""
    llm = FakeLLM([
        ("content", '[{"subject": "S", "content": "C", "kind": "fact", "scope": "project"}]'),
    ])
    cfg = {
        "providers": [{"id": "deepseek", "api_key": "sk-provider-35", "base_url": "https://api.deepseek.com/v1", "models": []}],
        "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    }
    extractor = make_llm_fact_extractor(llm, cfg)
    out = asyncio.run(extractor([{"role": "user", "content": "hi"}]))
    assert len(out) == 1
    assert llm.calls[0]["api_key"] == "sk-provider-35"
    assert llm.calls[0]["provider_id"] == "deepseek"


def test_scope_prompt_fixed_project():
    """提取 prompt 固定 scope=project（默认归属当前项目，全局由用户确认时决定）。"""
    llm = FakeLLM([("content", "[]")])
    extractor = make_llm_fact_extractor(llm, {})
    asyncio.run(extractor([{"role": "user", "content": "hi"}]))
    prompt = llm.calls[0]["messages"][0]["content"]
    assert '"scope": "project"' in prompt
    assert '"scope": "project|global"' not in prompt


def test_extract_garbage_stream_returns_empty():
    llm = FakeLLM([("content", "抱歉，我没有提取到事实")])
    extractor = make_llm_fact_extractor(llm, {})
    out = asyncio.run(extractor([{"role": "user", "content": "hi"}]))
    assert out == []


def test_extract_no_parts_returns_empty():
    llm = FakeLLM([("content", "[{\"subject\":\"S\",\"content\":\"C\"}]")])
    extractor = make_llm_fact_extractor(llm, {})
    assert asyncio.run(extractor([])) == []


def test_default_config_has_facts_switch():
    ctx = DEFAULT_CONFIG["context"]
    assert ctx.get("facts_extract") is True
    assert ctx.get("facts_max_candidates", 0) >= 1
    assert ctx.get("facts_max_candidates") == 5


def test_prompt_only_long_term_user_facts():
    """提示词只收稳定用户信息与长期规则：kind 四类、可变类不入枚举、最多 5 条。"""
    llm = FakeLLM([("content", "[]")])
    extractor = make_llm_fact_extractor(llm, {})
    asyncio.run(extractor([{"role": "user", "content": "hi"}]))
    prompt = llm.calls[0]["messages"][0]["content"]
    assert '"convention|preference|constraint|fact"' in prompt
    assert "decision" not in prompt
    assert "todo" not in prompt
    assert "最多输出 5 条" in prompt
    assert "待办" in prompt
    assert "只从 user 消息提取" in prompt


def test_parse_drops_volatile_kinds():
    """decision（任务内决策）与 todo（待办）不再作为候选；稳定事实与长期规则保留。"""
    raw = json.dumps([
        {"subject": "A", "content": "本周先做接入", "kind": "todo"},
        {"subject": "B", "content": "改走异步方案", "kind": "decision"},
        {"subject": "C", "content": "用户叫 perry", "kind": "fact"},
        {"subject": "D", "content": "禁止直接改动生产环境", "kind": "constraint"},
    ])
    out = parse_candidates(raw)
    assert [c["subject"] for c in out] == ["C", "D"]
