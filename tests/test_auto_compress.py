"""自动压缩接入主流程 + 崩溃恢复不变量测试（评审记录 02 任务 1/2/3）。

验收点：
- 任务 1：turn 后自动压缩（compress_after_turn）触发条件（A 轮数 / B 占比）、LLM 摘要优先 /
  启发式回退、水位幂等、短会话不压
- 任务 2：压缩已 commit 后崩溃恢复——恢复上下文 = 表历史（摘要，archived 被过滤）+ journal
  回放（未落库轮次），不注入压缩前旧内容（不变量：journal 轮次不落库，压缩只动表行）
- 任务 3：压缩不再写 raw 目录（v3.18 归档标记，行内全留）

单测纯机械，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.core.context import config_var  # noqa: E402

_CFG = {
    "context": {"compress_turns": 6, "compress_ratio": 0.5, "max_context_tokens": 600000,
               "summary_pyramid": False},
    "checkpoint": {"enabled": True, "auto_resume": False, "max_age_hours": 24, "journal_max_bytes": 1048576},
}


class _FakeLLM:
    """模拟 LLMManager.stream_chat（summarizer 用）：直接返回固定摘要文本。"""

    def __init__(self, text="LLM摘要：压缩后总览"):
        self.text = text
        self.stream_chat_calls = []

    async def stream_chat(self, messages, user_message="", **kw):
        self.stream_chat_calls.append(messages)
        yield ("content", self.text)


def _seed_conv(tmp, turns: int, marker: str = ""):
    """建会话 + 写入 turns 轮 user/assistant 对话（第 2 条 assistant 带 marker 供归档断言）。"""
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mm.ensure_conversation(conv_id)
    for i in range(turns):
        mm.add_message(conv_id, "user", f"需求{i}", msg_type="normal", source="direct", speaker="user")
        content = f"{marker}回答{i}" if i == 1 else f"回答{i}"
        mm.add_message(conv_id, "assistant", content, msg_type="normal", source="direct", speaker="main")
    return mm, conv_id


def _run_compress(mm, conv_id, summarizer=None):
    if summarizer is not None:
        mm.summarizer = summarizer
    return asyncio.run(mm.compress_after_turn(conv_id))


def _msg_types(mm, conv_id):
    rows = mm.conn.execute(
        "SELECT msg_type, content FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
    ).fetchall()
    return [(r[0], r[1]) for r in rows]




def test_compress_after_turn_llm_summary():
    """A 轮数触发（10 轮 user ≥ 6）：LLM summarizer 生成摘要，旧 assistant 归档，水位推进；
    v3.19（P1）：user 原话永不压——全部 user 消息保持 normal。"""
    tmp = tempfile.mkdtemp(prefix="dc_ac_llm_")
    mm, conv_id = _seed_conv(tmp, 10)
    llm = _FakeLLM()
    from backend.memory.summarizer import make_llm_summarizer

    tok = config_var.set(_CFG)
    try:
        summary = _run_compress(mm, conv_id, summarizer=make_llm_summarizer(llm, {"model": "m", "api_key": "k", "base_url": "u"}))
    finally:
        config_var.reset(tok)

    assert summary and summary.startswith("LLM摘要：压缩后总览"), "应使用 LLM summarizer 产出摘要（附决策提醒后缀）"
    assert llm.stream_chat_calls, "summarizer 应调用 stream_chat"
    types = _msg_types(mm, conv_id)
    summaries = [c for t, c in types if t == "summary"]
    archived = [t for t, _ in types if t == "archived"]
    assert len(summaries) == 1 and summaries[0].startswith("LLM摘要：压缩后总览")
    assert len(archived) >= 1, "10 轮对话压掉最早几轮 assistant（保留最近 6 轮 assistant）"
    
    assert all(t == "normal" for t, c in types if c.startswith("需求")), "user 原话不得被压缩"
    
    tok = config_var.set(_CFG)
    try:
        assert _run_compress(mm, conv_id, summarizer=make_llm_summarizer(llm, {})) is None
    finally:
        config_var.reset(tok)


def test_compress_after_turn_heuristic_fallback():
    """无 summarizer（未注入）→ 回退启发式 _build_summary。"""
    tmp = tempfile.mkdtemp(prefix="dc_ac_heur_")
    mm, conv_id = _seed_conv(tmp, 10)
    tok = config_var.set(_CFG)
    try:
        summary = _run_compress(mm, conv_id, summarizer=None)
    finally:
        config_var.reset(tok)
    assert summary and "## 需求背景" in summary, "启发式摘要应按四维模板输出"
    types = _msg_types(mm, conv_id)
    assert any(t == "summary" for t, _ in types) and any(t == "archived" for t, _ in types)
    assert all(t == "normal" for t, c in types if c.startswith("需求")), "v3.19 P1：user 原话永不压"


def test_compress_after_turn_short_conv_skips():
    """短会话（< MIN_COMPRESS_MESSAGES=8）不压缩。"""
    tmp = tempfile.mkdtemp(prefix="dc_ac_short_")
    mm, conv_id = _seed_conv(tmp, 3)  
    tok = config_var.set(_CFG)
    try:
        assert _run_compress(mm, conv_id, summarizer=_FakeLLM()) is None
    finally:
        config_var.reset(tok)
    types = _msg_types(mm, conv_id)
    assert not any(t == "summary" for t, _ in types)
    assert not any(t == "archived" for t, _ in types)


def test_summarizer_uses_stream_chat():
    """make_llm_summarizer 闭包：走 stream_chat 单轮生成，事件 content/text 均拼接。"""
    tmp = tempfile.mkdtemp(prefix="dc_ac_sc_")
    mm, conv_id = _seed_conv(tmp, 1)
    from backend.memory.summarizer import make_llm_summarizer

    llm = _FakeLLM()

    class _TextLLM:
        async def stream_chat(self, messages, user_message="", **kw):
            yield ("text", "responses 分支摘要")

    summarizer = make_llm_summarizer(llm, {"model": "m", "api_key": "k", "base_url": "u"})
    out = asyncio.run(summarizer([{"role": "user", "content": "内容"}]))
    assert out == "LLM摘要：压缩后总览"
    summarizer2 = make_llm_summarizer(_TextLLM(), {})
    assert asyncio.run(summarizer2([{"role": "user", "content": "x"}])) == "responses 分支摘要"


def test_summarizer_resolves_providers_key():
    """顶层 api_key 为空 → summarizer 回退 roles.main → providers 解析（生产配置形态）。"""
    from backend.memory.summarizer import make_llm_summarizer

    class _CapLLM:
        def __init__(self):
            self.calls = []

        async def stream_chat(self, messages, user_message="", **kw):
            self.calls.append(kw)
            yield ("content", "来自 provider 的摘要")

    llm = _CapLLM()
    cfg = {
        "providers": [{"id": "deepseek", "api_key": "sk-prov-9", "base_url": "https://api.deepseek.com/v1", "models": []}],
        "roles": {"main": {"provider_id": "deepseek"}},
    }
    summarizer = make_llm_summarizer(llm, cfg)
    out = asyncio.run(summarizer([{"role": "user", "content": "内容"}]))
    assert out == "来自 provider 的摘要"
    assert llm.calls[0]["api_key"] == "sk-prov-9"
    assert llm.calls[0]["provider_id"] == "deepseek"


_KwCapLLM_TXT = '[{"subject": "s", "content": "c", "kind": "fact", "scope": "project", "importance": 0.5}]'


class _KwCapLLM:
    """捕获 stream_chat kwargs 的假 LLM（压缩跟牛马断言用）。"""

    def __init__(self, text="牛马摘要"):
        self.text = text
        self.calls = []

    async def stream_chat(self, messages, user_message="", **kw):
        self.calls.append(kw)
        yield ("content", self.text)


def test_summarizer_follows_worker_role():
    """压缩跟牛马：roles.worker 的 provider/model 优先于 roles.main（凭证按 worker 的 provider 解析）。"""
    from backend.memory.summarizer import make_llm_summarizer

    llm = _KwCapLLM()
    cfg = {
        "providers": [
            {"id": "deepseek", "api_key": "sk-main-1", "base_url": "https://api.deepseek.com/v1", "models": []},
            {"id": "zhipu", "api_key": "sk-worker-9", "base_url": "https://open.bigmodel.cn/api/paas/v4", "models": []},
        ],
        "roles": {
            "main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"},
            "worker": {"provider_id": "zhipu", "model": "glm-5.2"},
        },
    }
    asyncio.run(make_llm_summarizer(llm, cfg)([{"role": "user", "content": "内容"}]))
    assert llm.calls[0]["model"] == "glm-5.2", "摘要应使用牛马配置的模型"
    assert llm.calls[0]["provider_id"] == "zhipu"
    assert llm.calls[0]["api_key"] == "sk-worker-9", "api_key 应取牛马 provider 的凭证"
    assert llm.calls[0]["base_url"] == "https://open.bigmodel.cn/api/paas/v4"


def test_summarizer_worker_missing_falls_back_main():
    """roles.worker 未配置 → 回退 roles.main（旧配置形态不回归）。"""
    from backend.memory.summarizer import make_llm_summarizer

    llm = _KwCapLLM()
    cfg = {
        "providers": [{"id": "deepseek", "api_key": "sk-main-1", "base_url": "https://api.deepseek.com/v1", "models": []}],
        "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"}},
    }
    asyncio.run(make_llm_summarizer(llm, cfg)([{"role": "user", "content": "内容"}]))
    assert llm.calls[0]["model"] == "deepseek-v4-pro"
    assert llm.calls[0]["provider_id"] == "deepseek"


def test_summarizer_hot_reload_and_conv_override():
    """config_var 中较新配置优先于构造快照（运行中改牛马模型热生效）；
    会话级 role_overrides 的 worker 覆盖优先于全局 roles.worker。"""
    from backend.core.context import config_var, role_overrides_cache_var
    from backend.memory.summarizer import make_llm_summarizer

    llm = _KwCapLLM()
    snapshot_cfg = {
        "providers": [{"id": "zhipu", "api_key": "sk-1", "base_url": "https://open.bigmodel.cn/api/paas/v4", "models": []}],
        "roles": {"worker": {"provider_id": "zhipu", "model": "glm-5.2"}},
    }
    live_cfg = {
        "providers": [
            {"id": "zhipu", "api_key": "sk-1", "base_url": "https://open.bigmodel.cn/api/paas/v4", "models": []},
            {"id": "opencode-go", "api_key": "sk-go", "base_url": "https://opencode.ai/zen/go/v1", "models": []},
        ],
        "roles": {"worker": {"provider_id": "opencode-go", "model": "kimi-k2.7-code"}},
    }
    summarizer = make_llm_summarizer(llm, snapshot_cfg)
    tok = config_var.set(live_cfg)
    try:
        asyncio.run(summarizer([{"role": "user", "content": "内容"}]))
    finally:
        config_var.reset(tok)
    assert llm.calls[-1]["model"] == "kimi-k2.7-code", "config_var 较新配置应优先于构造快照"

    tok = config_var.set(live_cfg)
    tok2 = role_overrides_cache_var.set({"worker": {"provider_id": "zhipu", "model": "glm-5.2"}})
    try:
        asyncio.run(summarizer([{"role": "user", "content": "内容"}]))
    finally:
        role_overrides_cache_var.reset(tok2)
        config_var.reset(tok)
    assert llm.calls[-1]["model"] == "glm-5.2" and llm.calls[-1]["provider_id"] == "zhipu", \
        "会话级 worker 覆盖应优先于全局 roles.worker"


def test_fact_extractor_follows_worker_role():
    """事实提取（压缩链路）同样跟随牛马配置。"""
    from backend.memory.fact_extractor import make_llm_fact_extractor

    llm = _KwCapLLM(text=_KwCapLLM_TXT)
    cfg = {
        "providers": [
            {"id": "deepseek", "api_key": "sk-main-1", "base_url": "https://api.deepseek.com/v1", "models": []},
            {"id": "zhipu", "api_key": "sk-worker-9", "base_url": "https://open.bigmodel.cn/api/paas/v4", "models": []},
        ],
        "roles": {
            "main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"},
            "worker": {"provider_id": "zhipu", "model": "glm-5.2"},
        },
    }
    out = asyncio.run(make_llm_fact_extractor(llm, cfg)([{"role": "user", "content": "约定：路径原样保留"}]))
    assert llm.calls[0]["model"] == "glm-5.2", "事实提取应使用牛马配置的模型"
    assert llm.calls[0]["provider_id"] == "zhipu"
    assert out and out[0]["content"] == "c", "候选应正常解析落位"


_ROLE_FALLBACK_CFG = {
    "providers": [
        {"id": "zhipu", "api_key": "sk-worker-9", "base_url": "https://open.bigmodel.cn/api/paas/v4", "models": []},
        {"id": "deepseek", "api_key": "sk-sub-1", "base_url": "https://api.deepseek.com/v1", "models": []},
    ],
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"},
        "worker": {"provider_id": "zhipu", "model": "glm-5.2"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-chat"},
    },
}


class _RoleFailLLM:
    """按模型名决定失败方式的假 LLM（worker→subtask 角色回退断言用）。"""

    def __init__(self, fail_models=("glm-5.2",), fail_mode="raise", text="临时工摘要"):
        self.fail_models = set(fail_models)
        self.fail_mode = fail_mode
        self.text = text
        self.calls = []

    async def stream_chat(self, messages, user_message="", **kw):
        self.calls.append(kw)
        if kw.get("model") in self.fail_models:
            if self.fail_mode == "raise":
                raise RuntimeError(f"{kw.get('model')} 不可用")
            yield ("stream_error", f"{kw.get('model')} 流中断")
            return
        yield ("content", self.text)


def test_summarizer_worker_error_falls_back_subtask():
    """牛马模型报错（调用抛异常）→ 自动改用临时工角色模型重试并产出摘要。"""
    from backend.memory.summarizer import make_llm_summarizer

    llm = _RoleFailLLM(fail_models=("glm-5.2",), fail_mode="raise")
    out = asyncio.run(make_llm_summarizer(llm, _ROLE_FALLBACK_CFG)([{"role": "user", "content": "内容"}]))
    assert out == "临时工摘要", "牛马失败后应由临时工模型产出摘要"
    assert llm.calls[0]["model"] == "glm-5.2" and llm.calls[0]["provider_id"] == "zhipu"
    assert llm.calls[1]["model"] == "deepseek-chat" and llm.calls[1]["provider_id"] == "deepseek"
    assert llm.calls[1]["api_key"] == "sk-sub-1", "回退调用应使用临时工 provider 的凭证"


def test_summarizer_stream_error_event_falls_back_subtask():
    """牛马流中断（stream_error 事件，stream_chat 不抛异常）同样触发临时工回退。"""
    from backend.memory.summarizer import make_llm_summarizer

    llm = _RoleFailLLM(fail_models=("glm-5.2",), fail_mode="stream_error")
    out = asyncio.run(make_llm_summarizer(llm, _ROLE_FALLBACK_CFG)([{"role": "user", "content": "内容"}]))
    assert out == "临时工摘要", "stream_error 事件应被视为失败并回退临时工"
    assert len(llm.calls) == 2 and llm.calls[1]["model"] == "deepseek-chat"


def test_summarizer_all_roles_fail_raises_no_same_creds_retry():
    """两角色都失败 → 异常上抛（压缩函数回退启发式摘要）；
    worker/subtask 凭证相同（均未配置同落 main）时不重复调用。"""
    from backend.memory.summarizer import make_llm_summarizer

    llm = _RoleFailLLM(fail_models=("glm-5.2", "deepseek-chat"), fail_mode="raise")
    try:
        asyncio.run(make_llm_summarizer(llm, _ROLE_FALLBACK_CFG)([{"role": "user", "content": "内容"}]))
        raised = False
    except RuntimeError:
        raised = True
    assert raised, "两角色都失败应上抛异常"
    assert len(llm.calls) == 2, "失败后每角色最多调用一次"

    llm2 = _RoleFailLLM(fail_models=("deepseek-v4-pro",), fail_mode="raise")
    cfg2 = {"providers": [], "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-pro"}}}
    try:
        asyncio.run(make_llm_summarizer(llm2, cfg2)([{"role": "user", "content": "内容"}]))
        raised2 = False
    except RuntimeError:
        raised2 = True
    assert raised2
    assert len(llm2.calls) == 1, "worker/subtask 凭证相同（同落 main）时不应重复调用"


def test_fact_extractor_falls_back_subtask():
    """事实提取：牛马失败 → 临时工模型重试并解析出候选。"""
    from backend.memory.fact_extractor import make_llm_fact_extractor

    llm = _RoleFailLLM(fail_models=("glm-5.2",), fail_mode="raise", text=_KwCapLLM_TXT)
    out = asyncio.run(make_llm_fact_extractor(llm, _ROLE_FALLBACK_CFG)([{"role": "user", "content": "约定：路径原样保留"}]))
    assert llm.calls[0]["model"] == "glm-5.2"
    assert llm.calls[1]["model"] == "deepseek-chat"
    assert out and out[0]["content"] == "c", "回退后候选应正常解析落位"


def test_compress_no_raw_dir():
    """压缩后不创建/不写 memory/<conv>/raw（v3.18 归档标记，评审记录 02 任务 3）。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_ac_raw_")
    mm, conv_id = _seed_conv(tmp, 7)
    tok = config_var.set(_CFG)
    try:
        _run_compress(mm, conv_id, summarizer=_FakeLLM())
    finally:
        config_var.reset(tok)
    raw_dir = os.path.join(mm.memory_dir, conv_id, "raw")
    assert not os.path.isdir(raw_dir), "压缩不应创建 raw 目录"
    
    mm2 = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_ac_raw2_"))
    cid = mm2.create_conversation()["id"]
    assert not os.path.isdir(os.path.join(mm2.memory_dir, cid, "raw"))




def test_recovery_after_compress_no_old_content():
    """压缩已 commit（表含 summary + archived）+ 崩溃 turn journal 回放 →
    恢复上下文 = 摘要（表）+ 本 turn 轮次（journal），不含压缩前旧内容（不变量锁定）。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, build_messages, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_ac_rec_")
    mm, conv_id = _seed_conv(tmp, 8, marker="独特旧内容A")
    
    
    from backend.memory.summarizer import make_llm_summarizer

    mm.summarizer = make_llm_summarizer(_FakeLLM(), {"model": "m", "api_key": "k", "base_url": "u"})
    tok = config_var.set(_CFG)
    try:
        asyncio.run(mm.force_compress(conv_id))
    finally:
        config_var.reset(tok)
    
    types = _msg_types(mm, conv_id)
    assert any(t == "summary" for t, _ in types)
    archived_contents = [c for t, c in types if t == "archived"]
    assert any("独特旧内容A" in c for c in archived_contents), "被压消息应归档行内全留"

    
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    ckpt.mark_started(turn=1, mode="explore", token_total=50)
    for e in [
        {"seq": 1, "role": "assistant", "content": "执行中", "reasoning_content": "",
         "tool_calls": [{"id": "tc-z", "function": {"name": "file_read", "arguments": "{}"}}]},
        {"seq": 2, "role": "tool", "tool_call_id": "tc-z", "name": "file_read",
         "content": "<tool_result>done</tool_result>", "success": True},
    ]:
        ckpt.append_journal(e)

    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)

    class _Ws:
        def __init__(self):
            self.sent = []

        async def send_json(self, payload):
            self.sent.append(payload)

    class _LLM:
        async def stream_chat_with_tools(self, *a, **kw):
            yield ("text", "已从检查点恢复继续。")
            yield ("usage", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_LLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state, ctx, st))

    
    assert any(e.get("type") == "pipeline_recovered" for e in ws.sent)
    msgs = build_messages(state, ctx, role="main", persona="host")
    contents = [m.get("content", "") for m in msgs]
    joined = "\n".join(contents)
    
    assert "LLM摘要：压缩后总览" in joined, "压缩摘要应注入上下文"
    
    assert "独特旧内容A" not in joined, "恢复不得注入压缩前旧内容（P0 语义）"
    
    assert "执行中" in joined, "journal assistant 轮次应回放"
    assert "done" in joined, "journal tool 结果应回放"
