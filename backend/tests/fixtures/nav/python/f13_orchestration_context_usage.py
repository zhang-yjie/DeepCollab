"""orchestration/context_usage.py — 上下文占用估算 + 模型上下文窗口映射。

供 UI 显示「上下文比例」：used = 当前会话未压缩消息的 token 估算（与
memory/store.py 的压缩口径一致，_estimate_tokens），window = 该会话活跃模型
的上下文窗口大小。ratio = used / window（百分比，前端展示）。

注（§5.4 v3.13）：自动压缩判定已与窗口解耦——走 context 段三参数双触发
（A 轮数 compress_turns / B 内容占比 compress_ratio × max_context_tokens，
见 memory/store.py _auto_compress_eligible）；本模块窗口表仅服务前端展示与
未来其他按窗口计算的消费点。
"""

from backend.memory.store import _estimate_tokens




MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "deepseek-v4-flash": 1000000,
    "deepseek-v4-pro": 1000000,
    "deepseek-v4-flash-free": 1000000,
    
}
DEFAULT_CONTEXT_WINDOW = 128000


BSTATE_ORDER = [
    "entry", "main_analyze", "wait_user", "collect_context", "main_plan",
    "plan_review", "main_phase", "phase_init", "explore_plan", "wait_confirm",
    "planner_split", "planner_qa", "subtask_dispatch", "subtask_verify",
    "main_exec", "main_summary", "inspector", "abort", "final",
]


def context_window_for_model(model: str, cfg: dict | None = None) -> int:
    """按模型名取上下文窗口大小（优先级：① 供应商配置 models[].context_window
    ——自定义模型在设置面板声明的最大上下文长度；② 内置静态表；③ 默认 128K）。"""
    if not model:
        return DEFAULT_CONTEXT_WINDOW
    if cfg:
        for p in (cfg.get("providers") or []):
            if not isinstance(p, dict):
                continue
            for m in (p.get("models") or []):
                if not isinstance(m, dict):
                    continue
                if m.get("name") == model and m.get("context_window"):
                    try:
                        return int(m["context_window"])
                    except (TypeError, ValueError):
                        pass
    for prefix, window in MODEL_CONTEXT_WINDOWS.items():
        if model.startswith(prefix):
            return window
    return DEFAULT_CONTEXT_WINDOW


def estimate_context_used(conv_id: str, memory) -> int:
    """估算会话当前上下文占用（token）：所有 normal + summary 消息的文本估算。

    与压缩阈值口径一致（memory/store.py:356 对 normal 消息求和）。压缩后
    summary 消息计入，近似反映"实际送入 LLM 的正文规模"。
    """
    try:
        
        with memory.conn_lock:
            rows = memory.conn.execute(
                "SELECT content FROM messages WHERE conversation_id = ? AND msg_type IN ('normal', 'summary')",
                (conv_id,),
            ).fetchall()
        return sum(_estimate_tokens(r[0] or "") for r in rows)
    except Exception:
        return 0


def fsm_progress(b_state: str) -> float:
    """BState → 0-100 进度（ENTRY=0，FINAL=100，ABORT=95）。"""
    try:
        idx = BSTATE_ORDER.index(b_state)
    except ValueError:
        return 0.0
    denom = len(BSTATE_ORDER) - 1
    return round(idx / denom * 100, 1)
