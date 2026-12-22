"""Model pricing table — 单位：元/百万 token。

input / output / cached_input 三档。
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
    "mimo-v2.5-pro": {"input": 0.3, "output": 0.6, "cached_input": 0.05},
    "mimo-v2.5": {"input": 0.3, "output": 0.6, "cached_input": 0.05},
}


def calc_cost(model: str, usage: dict | None) -> float:
    """计算单次 LLM 调用的花费（元）。

    Args:
        model: 模型标识符（如 "deepseek-v4-flash"）
        usage: API 返回的 usage 字典，含 prompt_tokens / completion_tokens，
               缓存命中 token 优先读顶层 prompt_cache_hit_tokens（client.py 平铺格式），
               兼容嵌套 prompt_tokens_details.cached_tokens（OpenAI/DeepSeek 原生格式）

    Returns:
        花费金额（元）。模型无 pricing 表时按 0 计并记 warn。
    """
    pricing = MODEL_PRICING.get(model)
    if pricing is None:
        logger.warning(f"calc_cost: model '{model}' not in MODEL_PRICING, cost counted as 0")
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