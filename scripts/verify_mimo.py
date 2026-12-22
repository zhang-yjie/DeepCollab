# -*- coding: utf-8 -*-
"""验证：load_config 读取 + inspector 凭证解析 + mimo-v2.5 真实调用（超时 60s）。"""
import asyncio
import sys

sys.path.insert(0, ".")

from backend.config import load_config
from backend.llm.providers import resolve_provider_credentials


async def main():
    cfg = load_config()
    print("temperature:", cfg.get("temperature"))
    print("providers:", [p.get("id") for p in cfg.get("providers", [])])

    model, api_key, base_url, api_format = resolve_provider_credentials(
        cfg.get("providers", []), "opencode-go", "mimo-v2.5"
    )
    print("inspector 凭证:", model, "|", base_url, "| key:", (api_key[:8] + "..." if api_key else "EMPTY"), "|", api_format)

    
    from backend.llm.client import LLMManager

    mgr = LLMManager()
    mgr.configure(providers=cfg.get("providers") or [], retry_cfg=cfg.get("llm_retry") or {})
    try:
        raw = await asyncio.wait_for(
            mgr.chat_completion(
                messages=[{"role": "user", "content": "回复两个字：收到"}],
                model=model,
                api_key=api_key,
                base_url=base_url,
                temperature=0.1,
                api_format=api_format,
            ),
            timeout=60,
        )
        print("mimo-v2.5 调用成功:", str(raw)[:200])
    except asyncio.TimeoutError:
        print("mimo-v2.5 调用超时（60s）")
    except Exception as e:
        print("mimo-v2.5 调用失败:", type(e).__name__, str(e)[:300])


asyncio.run(main())
