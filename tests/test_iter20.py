"""迭代 20：系统优化（v3.32 方案演进：手动分析 → 分析会话绑定）验收用例。

设计依据：docs/详细设计/11-未实施-系统优化（会话问题分析与优化会话）.md
（Agent 进化 L1，2026-08-09 方案演进 + v3.32 用户拍板：去掉优化开关，
点击「系统优化」按钮手动分析当前会话 → 生成对话分析和总结 → 创建分析会话
（skill=optimization、场景强绑定软件开发）绑定被分析会话 id）。

验收用例：
- T1 分析 LLM 超预算 → 熔断跳过（返回 None，不调 LLM）
- T2 analyze_conversation（mock LLM）→ 返回报告 dict（summary + issues）
- T3 POST /api/optimize-session：无会话/无内容提示；有内容 → 分析 → 建分析会话
      （skill=optimization、expertise=programming、报告为首条消息）
- T4 GET /api/optimize/reports：列出 skill=optimization 的分析会话
- T5 工具层保护：apply_patch 写 persona/系统级 skill/templates → 拒绝
- T6 白名单：validate_prompt_target（skill/expertise 放行、persona/系统级/穿越/二级拒绝）
- T7 状态流转：open → discussing → resolved/dismissed（issues 存储兼容保留）
- T8 普通文件写入不受影响（工作区内普通文件放行）

单测纯机械，0 真实 API 调用（LLM 点 mock）。
"""
import asyncio
import json
import os
import sys
import tempfile

from conftest import api_headers

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _isolated_data_dir(monkeypatch, prefix="dc_i20_"):
    """独立临时 data_dir（与 test_iter12 同模式：SUPERGUY_DATA_DIR 隔离 + main 注入内存 store）。"""
    tmp = tempfile.mkdtemp(prefix=prefix)
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    return tmp




class _FakeLLM:
    """返回预设文本的假 LLM（避免真实 API）。"""

    def __init__(self, resp: str):
        self.resp = resp
        self.calls = 0

    async def chat_completion(self, messages, **kwargs):
        self.calls += 1
        return self.resp


def test_t1_cost_cap_skip(monkeypatch):
    """预估成本超 COST_CAP → 熔断跳过（返回 None，不调 LLM）。"""
    import backend.evolution.analyze as A

    tmp = _isolated_data_dir(monkeypatch, "dc_i20_t1_")
    fake = _FakeLLM('{"summary":"x"}')

    import backend.llm.client as LC
    monkeypatch.setattr(LC, "LLMManager", lambda: fake)
    monkeypatch.setattr(A, "COST_CAP", 0.0001)  

    class FakeMem:
        def get_messages(self, cid):
            return [{"role": "user", "content": "x" * 5000}]

    report, fail_reason = asyncio.run(A.analyze_conversation("cA", FakeMem(), scene="programming", data_dir=tmp))
    assert report is None
    assert fail_reason, "成本熔断应返回失败原因"
    assert fake.calls == 0, "成本熔断不应发起 LLM 调用"


def test_t2_analyze_report(monkeypatch):
    """mock LLM 返回 {summary, issues} → 返回报告 dict（对话分析和总结 + 问题清单）。"""
    import backend.evolution.analyze as A

    tmp = _isolated_data_dir(monkeypatch, "dc_i20_t2_")
    resp = ('{"summary":"会话完成接口实现，评审发现字段错误。",'
            '"issues":[{"severity":"high","problem":"评审失败：字段错误","evidence":"verdict fail","suggestion":"检查字段名"}]}')
    fake = _FakeLLM(resp)

    import backend.llm.client as LC
    monkeypatch.setattr(LC, "LLMManager", lambda: fake)

    class FakeMem:
        def get_messages(self, cid):
            return [
                {"role": "user", "content": "帮我实现一个用户管理接口，包含创建、查询、更新、删除四个功能，参数需要做校验，返回结构要统一"},
                {"role": "assistant", "content": "好的，以下是实现思路：先定义数据模型，再实现四个接口，最后补充参数校验和统一返回结构。这是具体代码……"},
            ]

    report, _reason = asyncio.run(A.analyze_conversation("cB", FakeMem(), scene="programming", data_dir=tmp))
    assert report is not None and fake.calls == 1
    assert report["summary"] and "字段错误" in report["summary"]
    assert len(report["issues"]) == 1
    assert report["issues"][0]["problem"] == "评审失败：字段错误"
    assert report["issues"][0]["severity"] == "high"
    assert report["scene"] == "programming"
    
    monkeypatch.setattr(LC, "LLMManager", lambda: _FakeLLM("not json at all"))
    bad_report, bad_reason = asyncio.run(A.analyze_conversation("cB", FakeMem(), scene="programming", data_dir=tmp))
    assert bad_report is None and bad_reason




def test_t2b_build_analysis_input_truncation_marked():
    """_build_analysis_input：截断显式标注 + assistant 头尾取样（结论在尾部不丢）。
    修复 2026-08-11 实测误报根因：截断无标注 → 分析器把「摘要截断」误判为「回答被截断」。"""
    import backend.evolution.analyze as A

    
    long_assistant = "开头背景" + "x" * 300 + "关键结论在结尾部分" * 30
    msgs = [
        {"role": "user", "content": "问题一"},
        {"role": "assistant", "content": long_assistant},
        {"role": "internal", "content": "跳过我"},
    ]
    text = A._build_analysis_input(msgs)
    assert "跳过我" not in text, "internal 消息应被跳过"
    assert "关键结论在结尾部分" in text, "assistant 尾部结论应保留（头尾取样）"
    assert "中部省略" in text and "原文共" in text, "截断处应显式标注字数"
    assert "用户: 问题一" in text

    
    long_user = "用户问题" + "y" * 500
    text2 = A._build_analysis_input([{"role": "user", "content": long_user}])
    assert "已截断" in text2 and "原文共" in text2, "user 截断应有标注"

    
    text3 = A._build_analysis_input([{"role": "user", "content": "简单问题"}])
    assert text3 == "用户: 简单问题"


def _seed_trace_db(data_dir: str, events: list[tuple[str, str, dict]], conv_id: str):
    """在隔离 data_dir 建 chat.db 并写入 trace/messages/pipeline_state 数据。"""
    import json
    import sqlite3
    import os

    db = os.path.join(data_dir, "chat.db")
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE IF NOT EXISTS conversation_trace (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id TEXT NOT NULL,
            parent_conv_id TEXT, task_id TEXT, seq INTEGER NOT NULL,
            ts REAL NOT NULL, ev_ts REAL, kind TEXT NOT NULL, payload_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT, msg_type TEXT, source TEXT,
            created_at TEXT, speaker TEXT, options TEXT, images TEXT, image_desc TEXT,
            reasoning_content TEXT);
        CREATE TABLE IF NOT EXISTS pipeline_state (
            conv_id TEXT PRIMARY KEY, mode TEXT, gate TEXT, confirm_kind TEXT,
            turn_done INTEGER, requirement_confirmed INTEGER, plan_list TEXT);
    """)
    for i, (kind, payload) in enumerate(events, 1):
        con.execute(
            "INSERT INTO conversation_trace (conv_id, kind, seq, ts, payload_json) VALUES (?,?,?,?,?)",
            (conv_id, kind, i, i * 1000.0, json.dumps(payload, ensure_ascii=False)),
        )
    con.commit()
    con.close()


def test_t2c_trace_digest_turn_grouping(monkeypatch):
    """_build_trace_digest：按 start 切回合 + 补 completion_tokens/llm_truncated/落库完整度信号。
    覆盖 2026-08-11 实测的三误报场景：done 归属回合 1、shape 切换确认停 gate 归属回合 2、
    start=用户消息条数（非重复初始化）。"""
    import backend.evolution.analyze as A

    tmp = _isolated_data_dir(monkeypatch, "dc_i20_t2c_")
    conv = "c-digest"
    events = [
        ("error", {"type": "error", "content": "会话不存在，无法指定角色"}),
        ("start", {"type": "start", "content": "COT、react和TOT有啥区别"}),
        ("shape_decided", {"type": "shape_decided", "shape_id": "answer"}),
        ("mode_decided", {"type": "mode_decided", "mode": "solo"}),
        ("llm_request", {"type": "llm_request", "request_id": "r4", "messages": {"count": 8}}),
        ("llm_response", {"type": "llm_response", "content": "（摘要）", "usage": {"completion_tokens": 663, "total_tokens": 6436}}),
        ("done", {"type": "done", "mode": "solo", "content": "完整回答全文"}),
        ("pipeline_progress", {"type": "pipeline_progress", "mode": "solo", "gate": None}),
        ("start", {"type": "start", "content": "推理跑偏如何应对"}),
        ("shape_switch_confirm", {"type": "shape_switch_confirm", "decision": {"rule": "complexity_upgrade", "from_shape": "answer", "to_shape": "answer", "need_confirm": True}}),
        ("pipeline_progress", {"type": "pipeline_progress", "mode": "solo", "gate": "wait_confirm"}),
    ]
    _seed_trace_db(tmp, events, conv)
    
    import sqlite3, os
    con = sqlite3.connect(os.path.join(tmp, "chat.db"))
    con.execute("INSERT INTO messages (conversation_id, role, content) VALUES (?, 'assistant', ?)",
                (conv, "完整回答" * 300))
    con.execute("INSERT INTO pipeline_state (conv_id, mode, gate, confirm_kind, turn_done, plan_list) "
                "VALUES (?, 'solo', 'wait_confirm', 'shape_switch', 0, '[]')", (conv,))
    con.commit()
    con.close()

    digest = A._build_trace_digest(conv)
    assert "回合数 2" in digest, "两轮用户消息 → 2 回合（start=用户消息条数，非重复初始化）"
    assert "回合 1" in digest and "回合 2" in digest
    assert "正常完成" in digest, "回合 1 有 done → 正常完成"
    assert "completion_tokens 累计 663" in digest, "应输出 completion_tokens（判断输出完整，而非看截断文本）"
    assert "无 llm_truncated" in digest, "应输出无截断信号"
    assert "assistant 消息已完整落库 1 条" in digest, "应输出落库完整度（正文以 messages 表为准）"
    assert "shape_switch_confirm" in digest, "应输出切换确认事件"
    assert "gate=wait_confirm" in digest, "回合 2 停在等待确认"
    assert "前置段" in digest, "start 之前的事件应单列前置段（历史 error 不混入回合）"




def test_t3_optimize_session_api(monkeypatch):
    """POST /api/optimize-session（手动分析）：无会话/无内容提示；有内容 → 分析 → 建分析会话
    （skill=optimization、场景绑定软件开发（v3.88 用户拍板：系统优化会话按软件开发类场景
    处理，不再绑定系统优化内置场景）、parent_id=源会话、报告为首条消息）。

    v3.33：分析会话不再强绑定 programming——场景从源会话继承（源会话无场景 → 空，
    报告尾注不写死「软件开发」）；parent_id 绑定源会话（此前 None）。
    v3.7x（用户拍板）：分析会话默认绑定「系统优化」内置场景（expertise=system-optimization），
    不再依赖源会话/项目是否设过场景；报告尾注固定写「系统优化」。
    v3.88（用户拍板）：改绑「软件开发」（programming），系统优化场景不再对用户暴露。
    """
    from fastapi.testclient import TestClient

    import backend.main as M

    tmp = _isolated_data_dir(monkeypatch, "dc_i20_t3_")
    from backend.memory.store import MemoryManager

    M.memory = MemoryManager(data_dir=tmp)
    client = TestClient(M.app, headers=api_headers())

    
    r = client.post("/api/optimize-session", json={})
    d = r.json()
    assert d.get("ok") is False and "打开一个会话" in d.get("message", ""), d

    
    proj = M.memory.create_project("P", os.path.join(tmp, "p"))
    cid = M.memory.create_conversation(project_id=proj["id"])["id"]
    r = client.post("/api/optimize-session", json={"conv_id": cid})
    d = r.json()
    assert d.get("ok") is False and "对话内容" in d.get("message", ""), d

    
    resp = ('{"summary":"该会话完成了 git 超时排查，结论明确。",'
            '"issues":[{"severity":"medium","problem":"hosts 映射过时","evidence":"hosts 仍指向旧 IP","suggestion":"更新 hosts"}]}')
    fake = _FakeLLM(resp)

    import backend.llm.client as LC
    monkeypatch.setattr(LC, "LLMManager", lambda: fake)

    M.memory.add_message(cid, "user", "每次 git push 都超时，帮我排查一下", msg_type="normal", source="direct", speaker="user")
    M.memory.add_message(cid, "assistant", "我先检查网络和 git 配置，然后定位原因", msg_type="normal", source="direct", speaker="main")

    r = client.post("/api/optimize-session", json={"conv_id": cid})
    d = r.json()
    assert d.get("ok") is True and d.get("conversation_id"), d
    assert d.get("title", "").startswith("系统优化："), d
    new_id = d["conversation_id"]

    conv2 = M.memory.get_conversation(new_id)
    
    assert conv2["expertise"] == ["programming"], "分析会话绑定软件开发场景（v3.88）"
    assert conv2["parent_id"] == cid, "分析会话绑定 parent_id=源会话"
    assert conv2["skill"] == "optimization", "分析会话用 skill=optimization 标记"
    msgs = M.memory.get_messages(new_id)
    assert msgs and "系统优化分析报告" in msgs[-1]["content"], msgs
    assert "git 超时排查" in msgs[-1]["content"] and "hosts 映射过时" in msgs[-1]["content"], msgs[-1]["content"]

    
    M.memory.set_expertise(cid, ["programming"])
    r2 = client.post("/api/optimize-session", json={"conv_id": cid})
    d2 = r2.json()
    assert d2.get("ok") is True, d2
    conv3 = M.memory.get_conversation(d2["conversation_id"])
    assert conv3["expertise"] == ["programming"], conv3
    assert conv3["parent_id"] == cid, conv3
    msgs3 = M.memory.get_messages(d2["conversation_id"])
    assert "系统优化" in msgs3[-1]["content"], msgs3[-1]["content"]

    
    rr = client.get("/api/optimize/reports")
    rl = (rr.json().get("reports") or [])
    assert any(x["id"] == new_id for x in rl), rl




def test_t6_tool_guard_rejects_prompts(monkeypatch):
    """apply_patch 写 persona / 系统级 skill / templates → 拒绝（不落盘）。"""
    from backend.tools.apply_patch_tool import ApplyPatchTool
    from backend.tools.file_tools import set_workspace

    set_workspace(BACKEND_ROOT)

    async def run():
        wt = ApplyPatchTool()
        for rel in (
            "backend/prompts/personas/host.md",
            "backend/prompts/skills/inspector-standard.md",
            "backend/prompts/core/system-core.md",
        ):
            r = await wt.execute(patch=f"*** Begin Patch\n*** Add File: {rel}\n+x\n*** End Patch")
            assert not r.success and "白名单" in r.message, (rel, r)

    asyncio.run(run())


def test_t7_whitelist_validate():
    """validate_prompt_target：expertise 放行；persona/core/guides/skills/穿越/二级拒绝（v3.63：skills 已删除）。"""
    from backend.evolution.whitelist import prompts_root, validate_prompt_target

    root = prompts_root()
    assert root.endswith(os.path.join("backend", "prompts"))
    assert validate_prompt_target(os.path.join(root, "expertise", "programming.md")) is True
    assert validate_prompt_target(os.path.join(root, "skills", "learning.md")) is False
    assert validate_prompt_target(os.path.join(root, "skills", "inspector-standard.md")) is False
    assert validate_prompt_target(os.path.join(root, "personas", "host.md")) is False
    assert validate_prompt_target(os.path.join(root, "core", "system-core.md")) is False
    
    assert validate_prompt_target(os.path.join(root, "guides", "env", "command-env-win32.md")) is False
    assert validate_prompt_target(os.path.join(root, "skills", "sub", "x.md")) is False
    assert validate_prompt_target(os.path.join(root, "..", "skills", "x.md")) is False




def test_t8_status_flow(monkeypatch):
    """open → discussing → resolved/dismissed 全链路。"""
    import backend.evolution.issues as I

    tmp = _isolated_data_dir(monkeypatch, "dc_i20_t8_")
    I.append_issues("c1", [{"problem": "问题A"}, {"problem": "问题B"}], data_dir=tmp)
    assert len(I.open_issues(tmp)) == 2
    assert I.mark_issues_by_conv(["c1"], "discussing", data_dir=tmp) == 2
    assert I.open_issues(tmp) == []
    items = I.load_issues(tmp)
    assert I.mark_issue(items[0]["id"], "resolved", data_dir=tmp) is True
    assert I.mark_issue(items[1]["id"], "dismissed", data_dir=tmp) is True
    statuses = {i["status"] for i in I.load_issues(tmp)}
    assert statuses == {"resolved", "dismissed"}




def test_t9_normal_apply_patch_ok():
    """工作区内普通文件写入不受 prompts/ 保护影响。"""
    from backend.tools.apply_patch_tool import ApplyPatchTool
    from backend.tools.file_tools import set_workspace

    tmp = tempfile.mkdtemp(prefix="dc_i20_t9_")
    try:
        set_workspace(tmp)
        async def run():
            wt = ApplyPatchTool()
            r = await wt.execute(patch="*** Begin Patch\n*** Add File: a.txt\n+hello\n*** End Patch")
            assert r.success, r
        asyncio.run(run())
        with open(os.path.join(tmp, "a.txt"), encoding="utf-8") as f:
            assert f.read() == "hello\n"
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
