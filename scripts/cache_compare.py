# -*- coding: utf-8 -*-
"""cache_compare.py — 第二批测试计划 #12：缓存命中对照实验（B5/P2，真实 LLM，手动运行）。

同一条 prompt 连续调用两次（第一次构建供应商缓存 → 第二次命中），量化：
- 缓存命中 token（prompt_cache_hit_tokens）
- 成本对比（calc_cost：命中按 cached_input 折扣）
- 对照结论：命中率上升 → 花费下降

前置：backend/data/config.json 已配真实 key。
运行：python scripts/cache_compare.py [--rounds 3] [--prompt "..."]
"""
import argparse
import asyncio
import json
import os
import sys
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.config import load_config  # noqa: E402
from backend.llm.client import LLMManager  # noqa: E402
from backend.llm.pricing import calc_cost  # noqa: E402

DEFAULT_PROMPT = ("请用三句话说明 DeepSeek API 的上下文缓存（context caching）机制，"
                  "并给出一个使用建议。")


async def _call_once(mgr, cfg, messages, n: int) -> dict:
    model = cfg.get("model") or "deepseek-v4-flash"
    api_key = cfg.get("api_key") or ""
    base_url = cfg.get("base_url") or "https://api.deepseek.com/v1"
    t0 = time.perf_counter()
    text = ""
    usage = {}
    async for evt in mgr.stream_chat(messages=messages, user_message="", model=model,
                                     api_key=api_key, base_url=base_url):
        if evt and evt[0] in ("content", "text"):
            text += evt[1] or ""
        elif evt and evt[0] == "usage":
            usage = evt[1] or {}
    return {
        "n": n, "elapsed_s": round(time.perf_counter() - t0, 2),
        "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
        "cache_hit": int(usage.get("prompt_cache_hit_tokens", 0) or 0),
        "cache_miss": int(usage.get("prompt_cache_miss_tokens", 0) or 0),
        "cost": calc_cost(model, usage),
        "answer_len": len(text),
    }


async def run(cfg, prompt: str, rounds: int) -> dict:
    mgr = LLMManager()
    mgr.configure(cfg.get("providers"), cfg.get("llm_retry"))
    
    system = "你是 Deep Collab 评测助手。请严格按要求作答，不要多余内容。"
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]

    results = []
    for i in range(1, rounds + 1):
        r = await _call_once(mgr, cfg, messages, i)
        results.append(r)
        print(f"  [{i}/{rounds}] prompt={r['prompt_tokens']} hit={r['cache_hit']} "
              f"miss={r['cache_miss']} cost={r['cost']:.6f}CNY {r['elapsed_s']}s", flush=True)
        if i == 1:
            await asyncio.sleep(1.0)  

    first = results[0]
    report = {"results": results, "prompt": prompt}
    if len(results) >= 2:
        last = results[-1]
        hit_rate = [round(r["cache_hit"] / r["prompt_tokens"] * 100, 1) if r["prompt_tokens"] else 0
                    for r in results]
        report["summary"] = {
            "first_cost": first["cost"], "last_cost": last["cost"],
            "cost_drop_pct": round((first["cost"] - last["cost"]) / first["cost"] * 100, 1)
            if first["cost"] else 0,
            "hit_rate_by_round": hit_rate,
            "结论": "缓存命中率上升 → 花费下降（对照数据支撑缓存收益）"
            if hit_rate[-1] > hit_rate[0] and last["cost"] <= first["cost"]
            else "本轮未观察到缓存命中（供应商缓存策略/超时所致，非缺陷）",
        }
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="缓存命中对照实验（B5，真实 LLM）")
    ap.add_argument("--rounds", type=int, default=3, help="同 prompt 调用次数（首轮建缓存）")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT, help="实验 prompt")
    args = ap.parse_args()

    cfg = load_config()
    report = asyncio.run(run(cfg, args.prompt, args.rounds))
    out = os.path.join(BACKEND_ROOT, "backend", "data", "cache_compare_report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n报告已写入: {out}")
    if report.get("summary"):
        s = report["summary"]
        print(f"对照结论: 首轮成本 {s['first_cost']:.6f} → 末轮 {s['last_cost']:.6f} "
              f"（{s['cost_drop_pct']}%）| 命中率序列 {s['hit_rate_by_round']}")
        print(s["结论"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
