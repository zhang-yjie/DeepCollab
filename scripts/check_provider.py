"""Provider 连通性验证脚本（迭代 0 验收项）。

临时读取 deep-agent 现有 data/config.json 的 provider 凭证（用户本机已有），
对设计默认模型 deepseek-v4-flash 发最小请求。密钥不写入 Deep Collab 仓库。
用法: python scripts/check_provider.py
"""

import asyncio
import json
import os
import sys
import tempfile


os.environ["SUPERGUY_DATA_DIR"] = tempfile.mkdtemp(prefix="dc_check_")

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

DEEP_AGENT_CONFIG = r"E:\personel\superguy\deep-agent\backend\data\config.json"


def find_provider_cfg(provider_id: str, model: str) -> dict:
    with open(DEEP_AGENT_CONFIG, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    for p in cfg.get("providers", []):
        if p.get("id") == provider_id:
            return {
                "api_key": p.get("api_key") or "",
                "base_url": p.get("base_url") or "",
                "model": model,
            }
    raise SystemExit(f"deep-agent config 中找不到 provider: {provider_id}")


async def main() -> None:
    from backend.llm.client import LLMManager

    pc = find_provider_cfg("deepseek", "deepseek-v4-flash")
    if not pc["api_key"]:
        raise SystemExit("deepseek provider 无 api_key，请先在 deep-agent 设置页配置")

    mgr = LLMManager()
    text = await mgr.chat_completion(
        messages=[{"role": "user", "content": "只回复四个字：连通成功"}],
        model=pc["model"],
        api_key=pc["api_key"],
        base_url=pc["base_url"],
        max_tokens=64,
    )
    print(f"OK  provider=deepseek model={pc['model']} reply={text.strip()!r}")


if __name__ == "__main__":
    asyncio.run(main())
