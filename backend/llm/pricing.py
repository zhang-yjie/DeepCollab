"""Model pricing table — 单位：元/百万 token。

input / output / cached_input 三档。
定价解析优先级：providers[].models[].pricing（设置面板按模型声明，换型号无需改代码）
> 本表内置默认；两者都查不到按 0 记账并记 warn。
"""

import logging

logger = logging.getLogger(__name__)

MODEL_PRICING = {
    
    "deepseek-v4-flash": {"input": 1.0, "output": 2.0, "cached_input": 0.02},
    "deepseek-v4-pro": {"input": 3.0, "output": 6.0, "cached_input": 0.025},
    
    "deepseek-v4-flash-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    "mimo-v2.5-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    "laguna-s-2.1-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    "ling-3.0-flash-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    "north-mini-code-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    "nemotron-3-ultra-free": {"input": 0.0, "output": 0.0, "cached_input": 0.0},
    
    "glm-5.2": {"input": 0.3, "output": 0.6, "cached_input": 0.05},
    "glm-5.1": {"input": 0.3, "output": 0.6, "cached_input": 0.05},
    "kimi-k2.7-code": {"input": 0.5, "output": 1.5, "cached_input": 0.1},
    "kimi-k2.6": {"input": 0.5, "output": 1.5, "cached_input": 0.1},
    "mimo-v2.5-pro": {"input": 3.0, "output": 6.0, "cached_input": 0.025},
    "mimo-v2.5": {"input": 1.0, "output": 2.0, "cached_input": 0.02},
    "mimo-v2.6-pro": {"input": 3.0, "output": 6.0, "cached_input": 0.025},
    "mimo-v2.6-flash": {"input": 1.0, "output": 2.0, "cached_input": 0.02},
    "mimo-v2.6-pro-ultraspeed": {"input": 30.0, "output": 60.0, "cached_input": 0.25},
}


def _declared_pricing(model: str, providers: list | None) -> dict | None:
    """按模型名查 providers[].models[].pricing 声明。

    input / output 必须可解析为数字；cached_input 缺省取 input（保守高估，不虚报低成本）。
    条目存在但声明非法时跳过该 provider 继续匹配（不阻断内置表兜底）。
    """
    if not providers or not model:
        return None
    for p in providers:
        if not isinstance(p, dict):
            continue
        for m in (p.get("models") or []):
            if not isinstance(m, dict) or m.get("name") != model:
                continue
            item = m.get("pricing")
            if not isinstance(item, dict):
                continue
            try:
                inp = float(item.get("input"))
                out = float(item.get("output"))
            except (TypeError, ValueError):
                continue
            cached = item.get("cached_input")
            if cached is None or str(cached).strip() == "":
                cached = inp
            else:
                try:
                    cached = float(cached)
                except (TypeError, ValueError):
                    cached = inp
            return {"input": inp, "output": out, "cached_input": cached}
    return None


def calc_cost(model: str, usage: dict | None, providers: list | None = None) -> float:
    """计算单次 LLM 调用的花费（元）。

    Args:
        model: 模型标识符（如 "deepseek-v4-flash"）
        usage: API 返回的 usage 字典，含 prompt_tokens / completion_tokens，
               缓存命中 token 优先读顶层 prompt_cache_hit_tokens（client.py 平铺格式），
               兼容嵌套 prompt_tokens_details.cached_tokens（OpenAI/DeepSeek 原生格式）
        providers: 可选，配置里的 providers 列表；其 models[].pricing 声明优先于内置表

    Returns:
        花费金额（元）。声明表与内置表都没有该模型时按 0 计并记 warn。
    """
    pricing = _declared_pricing(model, providers) or MODEL_PRICING.get(model)
    if pricing is None:
        logger.warning(f"calc_cost: model '{model}' 未定价（models[].pricing 与内置表均无），cost counted as 0")
        return 0.0

    usage = usage or {}  

    
    
    try:
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
    except (TypeError, ValueError):
        prompt_tokens = 0
    try:
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
    except (TypeError, ValueError):
        completion_tokens = 0

    
    
    
    
    cached_tokens = usage.get("prompt_cache_hit_tokens")
    if cached_tokens is None:  
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            cached_tokens = details.get("cached_tokens", 0)
    try:
        cached_tokens = int(cached_tokens or 0)
    except (TypeError, ValueError):
        cached_tokens = 0
    cached_tokens = max(0, cached_tokens)

    
    uncached_input = max(0, prompt_tokens - cached_tokens)

    cost = (
        uncached_input * pricing["input"]
        + completion_tokens * pricing["output"]
        + cached_tokens * pricing["cached_input"]
    ) / 1_000_000

    return round(cost, 8)
