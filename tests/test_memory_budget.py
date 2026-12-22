# -*- coding: utf-8 -*-
"""记忆系统阶段 A：上下文硬预算工具（backend/memory/budget.py）单元测试。"""
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from backend.memory.budget import (
    ContextBudgetManager,
    enforce_budget,
    estimate_messages_tokens,
    estimate_tokens,
)
from backend.orchestration.fsm import _apply_budget_cuts


def test_estimate_tokens_bytes_div_4():
    """已知字符串按 UTF-8 字节数 // 4 估算。"""
    assert estimate_tokens("") == 0            # 0 字节 // 4
    assert estimate_tokens("abcd") == 1        # 4 字节 // 4
    assert estimate_tokens("abcdefgh") == 2    # 8 字节 // 4
    assert estimate_tokens("中文") == 1        # 6 字节 // 4
    assert estimate_tokens("中文ab") == 2      # 8 字节 // 4


def test_estimate_messages_tokens_sum():
    """对 [{role, content}] 各字段估算求和；缺 content 按空串；name 存在时计入。"""
    msgs = [
        {"role": "user", "content": "abcd"},            # user=1 + abcd=1
        {"role": "assistant", "content": "abcdefgh"},   # assistant=2 + abcd...=2
        {"role": "system"},                             # system=1 + content 缺省空串=0
        {"role": "user", "content": "", "name": "abcd"},  # user=1 + ""=0 + abcd=1
    ]
    assert estimate_messages_tokens(msgs) == 2 + 4 + 1 + 2
    # name 为 None 时不计入
    assert estimate_messages_tokens([{"role": "user", "content": "abcd", "name": None}]) == 2


def test_default_budget_math():
    """默认配置：总预算 600000、预留 180000、记忆净预算 420000 的数学关系。"""
    mgr = ContextBudgetManager(None)
    assert mgr.enabled is True
    assert mgr.hard_limit() == 600000
    assert mgr.reserve() == 180000
    assert mgr.memory_budget() == 420000
    assert mgr.memory_budget() == mgr.hard_limit() - mgr.reserve()


def test_defaults_when_cfg_missing_or_empty():
    """cfg 缺省（None）与空 dict 时均回退默认值。"""
    assert ContextBudgetManager(None).hard_limit() == 600000
    assert ContextBudgetManager({}).hard_limit() == 600000
    assert ContextBudgetManager({"context": None}).hard_limit() == 600000
    assert ContextBudgetManager({"context": {}}).hard_limit() == 600000


def test_check_structure_and_over():
    """check 返回结构完整，over 布尔正确，layer_tokens 透传。"""
    mgr = ContextBudgetManager(None)
    res = mgr.check([{"role": "user", "content": "abcd"}])
    assert set(res.keys()) == {"enabled", "total_est", "budget", "over", "layer_tokens"}
    assert res["enabled"] is True
    assert res["total_est"] == 2
    assert res["budget"] == 420000
    assert res["over"] is False
    assert res["layer_tokens"] == {}
    # 超过净预算 420000 token
    big = [{"role": "user", "content": "x" * (420001 * 4)}]
    res2 = mgr.check(big, layer_tokens={"summary": 100})
    assert res2["over"] is True
    assert res2["layer_tokens"] == {"summary": 100}


def test_check_disabled_still_estimates():
    """硬预算关闭（hard_budget_enabled=false）时 enabled=False，但 total_est 仍正常计算。"""
    mgr = ContextBudgetManager({"context": {"hard_budget_enabled": False}})
    assert mgr.enabled is False
    res = mgr.check([{"role": "user", "content": "abcd"}])
    assert res["enabled"] is False
    assert res["total_est"] == 2


def _fake_msgs_layers(hist_n=8):
    """最小假数据：system / memory x2 / active_docs x1 / history xN / user x1，附层边界。"""
    doc_content = "[active 文档 a.py]\n" + "x" * 100
    msgs = [{"role": "system", "content": "SYS"}]
    msgs.append({"role": "system", "content": "MEM1"})
    msgs.append({"role": "system", "content": "MEM2"})
    msgs.append({"role": "system", "content": doc_content})
    for i in range(hist_n):
        msgs.append({"role": "user" if i % 2 == 0 else "assistant", "content": "hist%d" % i})
    user = {"role": "user", "content": "user-last"}
    msgs.append(user)
    layers = {
        "system": (0, 1),
        "memory": (1, 3),
        "active_docs": (3, 4),
        "history": (4, 4 + hist_n),
        "user": (4 + hist_n, 5 + hist_n),
    }
    return msgs, layers, user, doc_content


def test_budget_cut_level1_history_halved_user_kept():
    """level=1：历史层只保留最近一半条数，active 文档层每条内容字符截半，用户消息永存。"""
    msgs, layers, user, doc_content = _fake_msgs_layers(hist_n=8)
    out = _apply_budget_cuts(msgs, layers, 1)
    hist = [m for m in out if m["content"].startswith("hist")]
    # 8 条历史 -> 保留最近一半 4 条
    assert len(hist) == 4
    assert hist[0]["content"] == "hist4"
    assert hist[-1]["content"] == "hist7"
    # active 文档内容字符截半
    doc = [m for m in out if m["content"].startswith("[active 文档")]
    assert len(doc) == 1
    assert len(doc[0]["content"]) == len(doc_content) // 2
    # 用户消息永存且内容不变
    assert out[-1] == user


def test_budget_cut_level2_doc_deleted_user_kept():
    """level=2：删除 active 文档层，历史层只保留最近 10 条，用户消息永存。"""
    msgs, layers, user, doc_content = _fake_msgs_layers(hist_n=12)
    out = _apply_budget_cuts(msgs, layers, 2)
    # active 文档层被整层删除
    assert not any("[active 文档" in m["content"] for m in out)
    # 12 条历史 -> 只保留最近 10 条
    hist = [m for m in out if m["content"].startswith("hist")]
    assert len(hist) == 10
    assert hist[0]["content"] == "hist2"
    assert hist[-1]["content"] == "hist11"
    # 记忆层每条内容截半（"MEM1"/"MEM2" 各 4 字符 -> 截半后各 2 字符，不再以 MEM 开头）
    mem = [m for m in out if m["content"].startswith("ME")]
    assert len(mem) == 2
    assert all(len(m["content"]) == 2 for m in mem)
    # 用户消息永存且内容不变
    assert out[-1] == user


def _budget_fixture(hist_pairs=8):
    """1 条 system 主提示 + 3 条 system 辅助注入 + hist_pairs 对 user/assistant + 最后一条 user。"""
    msgs = [{"role": "system", "content": "M" * 400}]            # 主提示（索引 0，永不删）
    for i in range(3):
        msgs.append({"role": "system", "content": "INJ%d" % i})  # 辅助注入
    for i in range(hist_pairs):
        msgs.append({"role": "user", "content": "u%d-" % i + "x" * 400})
        msgs.append({"role": "assistant", "content": "a%d-" % i + "x" * 400})
    msgs.append({"role": "user", "content": "y" * 400})          # 最后一条用户消息（永不删）
    return msgs


def test_enforce_budget_trims_over_budget():
    """超限时先删辅助 system 注入、再删最旧历史对；主提示与最后一条 user 永存。"""
    msgs = _budget_fixture()
    mgr = ContextBudgetManager({"context": {"max_context_tokens": 2000}})
    assert mgr.check(msgs)["over"] is True  # 前置：fixture 确实超限（净预算 1400）
    out = enforce_budget(msgs, mgr)
    # a) 返回列表 token 估算 <= 预算
    res = mgr.check(out)
    assert res["total_est"] <= res["budget"]
    # b) 第一条 system 与最后一条 user 仍在（同对象）
    assert out[0] is msgs[0] and out[0]["role"] == "system"
    assert out[-1] is msgs[-1] and out[-1]["role"] == "user"
    # 辅助 system 注入全部被删，主提示保留
    assert not any(m["content"].startswith("INJ") for m in out)
    # d) 历史裁剪后仍成对：除最后一条 user 外，user 后必有 assistant
    for i in range(1, len(out) - 1):
        if out[i]["role"] == "user":
            assert out[i + 1]["role"] == "assistant"
    # 保留最近至少 5 对，且是最新的一批（旧对已被删）
    pairs = [
        m["content"] for i, m in enumerate(out)
        if m["role"] == "user" and i + 1 < len(out) and out[i + 1]["role"] == "assistant"
    ]
    assert len(pairs) >= 5
    assert all(c.startswith("u") for c in pairs)  # 仅剩历史 user（无 INJ 残留）


def test_enforce_budget_returns_same_list_when_within_budget():
    """未超限时列表原样返回（同一对象 / 元素 id 相同）。"""
    msgs = _budget_fixture()
    mgr = ContextBudgetManager(None)  # 默认净预算 420000，远大于 fixture
    out = enforce_budget(msgs, mgr)
    assert out is msgs
    assert [id(m) for m in out] == [id(m) for m in msgs]
