import asyncio
import json
import sys
from time import perf_counter

import httpx

sys.path.insert(0, ".")

from backend.config import load_config
from backend.llm.anthropic import build_payload, messages_url, parse_message
from backend.llm.client import _anthropic_send

PROMPT = (
    "一个箱子里有红球和蓝球共 37 个，红球比蓝球的 2 倍少 5 个。"
    "红球、蓝球各多少个？请逐步推导后再给结论。"
)
LEVELS = ["none", "low", "high", "max"]


def pick_target(cfg: dict, want_provider: str, want_model: str):
    for p in cfg.get("providers") or []:
        pid = str(p.get("id") or "")
        if want_provider and pid != want_provider:
            continue
        if not want_provider and str(p.get("api_format") or "") != "anthropic":
            continue
        names = [
            (m.get("name") if isinstance(m, dict) else str(m))
            for m in (p.get("models") or [])
        ]
        model = want_model or (names[0] if names else "")
        return pid, model, str(p.get("base_url") or ""), str(p.get("api_key") or ""), str(p.get("api_format") or "")
    return None


async def main():
    cfg = load_config()
    want_provider = sys.argv[1] if len(sys.argv) > 1 else ""
    want_model = sys.argv[2] if len(sys.argv) > 2 else ""
    target = pick_target(cfg, want_provider, want_model)
    if not target or not target[1]:
        print("没有可用的 anthropic provider/model")
        print("用法: python scripts/verify_anthropic_effort.py [provider_id] [model]")
        print("现有 provider:", json.dumps([
            {
                "id": p.get("id"),
                "api_format": p.get("api_format"),
                "models": [
                    (m.get("name") if isinstance(m, dict) else m)
                    for m in (p.get("models") or [])
                ],
            }
            for p in (cfg.get("providers") or [])
        ], ensure_ascii=False))
        return
    pid, model, base_url, api_key, fmt = target
    key_hint = api_key[:8] + "..." if api_key else "EMPTY"
    print(f"provider={pid} model={model} api_format={fmt} key={key_hint}")
    print(f"url={messages_url(base_url)}")
    print("-" * 100)
    async with httpx.AsyncClient(timeout=300) as client:
        for lv in LEVELS:
            payload = build_payload(
                messages=[{"role": "user", "content": PROMPT}],
                model=model,
                max_tokens=100000,
                temperature=0.1,
                reasoning_effort=lv,
            )
            sent = {
                k: payload.get(k)
                for k in ("thinking", "output_config")
                if payload.get(k)
            }
            t0 = perf_counter()
            try:
                resp = await _anthropic_send(
                    client,
                    base_url=base_url,
                    api_key=api_key,
                    payload=payload,
                    stream=False,
                )
                data = resp.json()
            except Exception as e:
                print(f"[{lv}] 失败 {type(e).__name__}: {str(e)[:500]}")
                continue
            elapsed = perf_counter() - t0
            text, reasoning, _calls, _usage = parse_message(data)
            blocks = [
                b.get("type")
                for b in (data.get("content") or [])
                if isinstance(b, dict)
            ]
            print(
                f"[{lv}] 请求体={json.dumps(sent, ensure_ascii=False)} "
                f"响应块={blocks} 思考字符={len(reasoning)} 正文字符={len(text)} "
                f"耗时={elapsed:.1f}s"
            )
            print(f"     usage={json.dumps(data.get('usage'), ensure_ascii=False)}")


asyncio.run(main())
