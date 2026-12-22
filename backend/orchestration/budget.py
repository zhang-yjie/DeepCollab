"""orchestration/budget.py — 按角色记账 + cost_total 累计 + 单轮预算监控（v3.23）。

与 deep-agent 版差异：角色集合改为五角色（§2.1），record_cost 对未知角色
setdefault 记账（不再丢账），缓存命中审计保留（仅 main 角色）。

v3.23（2026-08）：预算判定口径从「会话累计」改为「单轮（turn）增量」——
预算用于监控单次对话的 token 膨胀（项目初期代码问题导致），100 个简单问题
各自独立计一轮，不跨轮累计。record_cost 仍按会话累计记账（成本审计/展示用），
仅预算判定（check_budget_status / is_budget_exceeded）取轮内增量。
"""

import logging

from backend.llm.pricing import calc_cost
from backend.metrics import count_budget_exceed, count_budget_warn, record_llm
from backend.orchestration.state import PipelineState

logger = logging.getLogger(__name__)


def record_cost(
    state: PipelineState,
    role: str,
    model: str,
    usage: dict,
    providers: list | None = None,
) -> PipelineState:
    """记录一次 LLM 调用的花费到 state。

    Args:
        state: 当前 PipelineState（会被原地修改并返回）
        role: 角色名 (main / expert / worker / subtask / inspector)
        model: 所用模型标识符
        usage: API 返回的 usage 字典
        providers: 可选，配置里的 providers 列表；模型条目上的 pricing 声明优先于内置价格表。
            缺省时尝试从请求上下文 config_var 取（子会话等拿不到 ctx.config 的链路）

    Returns:
        修改后的 PipelineState（同一对象）
    """
    if providers is None:
        try:
            from backend.core.context import config_var

            providers = (config_var.get() or {}).get("providers")
        except Exception:
            providers = None
    cost = calc_cost(model, usage, providers)
    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)

    
    record_llm(usage)

    if role == "main":
        try:
            hit = int(usage.get("prompt_cache_hit_tokens") or 0)
            miss = int(usage.get("prompt_cache_miss_tokens") or 0)
        except (TypeError, ValueError):
            hit = miss = 0
        state.cache_hit_total = int(getattr(state, "cache_hit_total", 0) or 0) + hit
        state.cache_miss_total = int(getattr(state, "cache_miss_total", 0) or 0) + miss

    
    state.cost_by_role[role] = state.cost_by_role.get(role, 0.0) + cost
    state.cost_total += cost

    
    state.tokens_by_role[role] = state.tokens_by_role.get(role, 0) + prompt_tokens + completion_tokens

    logger.debug(
        f"budget: role={role} model={model} cost=¥{cost:.6f} "
        f"(in={prompt_tokens} out={completion_tokens}) "
        f"total=¥{state.cost_total:.4f}"
    )

    return state





def tokens_total(state: PipelineState) -> int:
    """会话累计 token（prompt + completion，与 record_cost 记账口径一致）。"""
    try:
        return int(sum((getattr(state, "tokens_by_role", None) or {}).values()) or 0)
    except (TypeError, ValueError):
        return 0


def turn_base(state: PipelineState, key: str) -> float:
    """轮内基点（main.py 每条用户消息开始时记录）；缺省 0 = 兼容旧状态/测试（退化会话累计）。"""
    try:
        return float(getattr(state, key, None) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def turn_tokens_total(state: PipelineState) -> int:
    """本轮 token 增量 = 会话累计 - 轮内基点（v3.23：预算按单轮判定，不跨轮累计）。"""
    return max(0, tokens_total(state) - int(turn_base(state, "_turn_base_tokens")))


def turn_cost_total(state: PipelineState) -> float:
    """本轮成本增量 = 会话累计 - 轮内基点（v3.23）。"""
    return max(0.0, float(state.cost_total or 0.0) - turn_base(state, "_turn_base_cost"))


def effective_budget(state: PipelineState, cfg: dict | None = None) -> tuple:
    """当前生效预算（供事件/前端展示）：返回 (budget_yuan, None, False)。

    2026-08-10（档位预算移除）：只剩用户手动预算（cost_budget，元）——token 档位轨已删。
    """
    if getattr(state, "cost_budget", None) is not None:
        return float(state.cost_budget), None, False
    return None, None, False


def is_budget_exceeded(state: PipelineState) -> bool:
    """检查本轮是否超出预算上限（用户手动预算 cost_budget 元轨；单轮口径 v3.23）。

    2026-08-10：token 档位轨已移除，只剩元轨。
    """
    if state.cost_budget is None:
        return False
    return turn_cost_total(state) >= state.cost_budget


def check_budget_status(state: PipelineState, cfg: dict | None = None) -> str:
    """预算分级检查：None（无预算/未达提示）/ "notice"（≥60%）/ "warn"（≥75%）/ "exceed"（≥100%）。

    2026-08-10（档位预算移除）：只按用户手动预算（cost_budget 元轨）判定。
    **单轮口径（v3.23）**：用量 = 本轮增量（会话累计 - 轮内基点），100 个简单问题不跨轮累计；
    无基点（旧状态/测试）退化为会话累计。
    阈值从 config budget.notice_ratio / warn_ratio 读取（默认 0.60 / 0.75）。
    """
    try:
        b = (cfg or {}).get("budget") or {}
        notice = float(b.get("notice_ratio", 0.60))
        warn = float(b.get("warn_ratio", 0.75))
    except (TypeError, ValueError):
        notice, warn = 0.60, 0.75

    if state.cost_budget is not None and state.cost_budget > 0:
        ratio = turn_cost_total(state) / state.cost_budget
        return _ratio_status(ratio, notice, warn)
    return "none"


def _ratio_status(ratio: float, notice: float, warn: float) -> str:
    if ratio >= 1.0:
        return "exceed"
    if ratio >= warn:
        return "warn"
    if ratio >= notice:
        return "notice"
    return "none"
