# -*- coding: utf-8 -*-
"""第二批测试计划 #12：缓存命中对照实验（缺口 B5/P2）——机械层。

覆盖：
1. 同任务「有缓存 vs 清缓存」成本对照：命中 token 按 cached_input 折扣计费 → 花费下降
   可量化（对照数据支撑缓存收益结论）
2. 缓存读取失败降级不抛错：usage 中缓存字段缺失/类型异常/嵌套损坏 → calc_cost 正常返回
3. budget.record_cost 链路：cache_hit_total / cache_miss_total 累计（/api/stats 数据源）

真实 LLM 对照实验见 scripts/cache_compare.py（手动运行）。
"""
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.llm.pricing import calc_cost  # noqa: E402




def test_cache_hit_costs_less():
    """同一次调用：命中缓存 vs 清缓存 → 成本下降可量化。"""
    usage = {"prompt_tokens": 100_000, "completion_tokens": 5_000}
    
    miss_cost = calc_cost("deepseek-v4-flash", dict(usage))
    
    hit_usage = dict(usage)
    hit_usage["prompt_cache_hit_tokens"] = 60_000
    hit_cost = calc_cost("deepseek-v4-flash", hit_usage)

    assert miss_cost > hit_cost, f"命中缓存应更便宜：miss={miss_cost} hit={hit_cost}"
    
    
    assert miss_cost == 0.11
    assert hit_cost == 0.0512  
    assert round((miss_cost - hit_cost) / miss_cost * 100, 1) == 53.5, "53.5% 成本下降可量化"


def test_full_hit_cheapest():
    """全命中：input 几乎全按缓存价（cached_input 档）。"""
    usage = {"prompt_tokens": 100_000, "completion_tokens": 0, "prompt_cache_hit_tokens": 100_000}
    cost = calc_cost("deepseek-v4-flash", usage)
    assert cost == 0.002, "100K 全命中 = 100K*0.02/1M = 0.002 元"




def test_cache_field_malformed_no_crash():
    """usage 缓存字段异常（类型错/嵌套损坏）→ calc_cost 不抛错、正常返回。"""
    base = {"prompt_tokens": 1000, "completion_tokens": 100}
    
    bad = dict(base, prompt_cache_hit_tokens="oops")
    assert isinstance(calc_cost("deepseek-v4-flash", bad), float)
    
    bad0 = dict(base, prompt_tokens="many", completion_tokens=None)
    assert isinstance(calc_cost("deepseek-v4-flash", bad0), float)
    assert calc_cost("deepseek-v4-flash", {"prompt_tokens": None, "completion_tokens": "x"}) == 0.0
    
    bad2 = dict(base, prompt_tokens_details={"cached_tokens": "x"})
    assert isinstance(calc_cost("deepseek-v4-flash", bad2), float)
    bad3 = dict(base, prompt_tokens_details="not-a-dict")
    assert isinstance(calc_cost("deepseek-v4-flash", bad3), float)
    
    assert calc_cost("deepseek-v4-flash", None) == 0.0
    
    bad4 = dict(base, prompt_tokens=100, prompt_cache_hit_tokens=500)
    cost = calc_cost("deepseek-v4-flash", bad4)
    assert cost >= 0, "缓存 token 超过 prompt 时应钳制（不引入错误数据）"


def test_nested_cached_tokens_fallback():
    """原生格式嵌套 prompt_tokens_details.cached_tokens 兼容。"""
    usage = {"prompt_tokens": 10_000, "completion_tokens": 0,
             "prompt_tokens_details": {"cached_tokens": 8_000}}
    cost = calc_cost("deepseek-v4-flash", usage)
    assert cost == (2000 * 1.0 + 8000 * 0.02) / 1_000_000




def test_record_cost_cache_totals():
    """record_cost 链路：main 角色 cache_hit_total/cache_miss_total 累计。"""
    from backend.orchestration.budget import record_cost

    class _State:
        cost_by_role = {}
        tokens_by_role = {}
        cost_total = 0.0
        cache_hit_total = 0
        cache_miss_total = 0

    st = _State()
    usage = {"prompt_tokens": 10_000, "completion_tokens": 100,
             "prompt_cache_hit_tokens": 6_000, "prompt_cache_miss_tokens": 4_000}
    record_cost(st, "main", "deepseek-v4-flash", usage)
    assert st.cache_hit_total == 6_000
    assert st.cache_miss_total == 4_000

    
    st2 = _State()
    record_cost(st2, "expert", "deepseek-v4-flash", usage)
    assert st2.cache_hit_total == 0
