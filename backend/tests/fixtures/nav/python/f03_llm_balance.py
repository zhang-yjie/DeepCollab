"""Balance query — 纯协议层余额查询。

只负责给定 api_key/base_url 调余额接口，不感知“角色”。
"""

import logging

import httpx
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


async def query_balance(api_key: str, base_url: str) -> dict:
    """查询 DeepSeek 兼容余额接口。返回 {balance, currency}。失败返回 {balance: None}。"""
    if not api_key:
        return {"balance": None, "currency": "USD"}

    parsed = urlparse(base_url)
    domain = f"{parsed.scheme}://{parsed.netloc}"
    url = domain + "/user/balance"
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            if resp.status_code == 200:
                data = resp.json()
                infos = data.get("balance_infos", [])
                if infos:
                    bal = infos[0].get("total_balance")
                    currency = infos[0].get("currency", "USD")
                    if bal is not None:
                        return {"balance": float(bal), "currency": currency}
                logger.warning(f"balance: {url} 200 但无 balance_infos 数据: {resp.text[:200]}")
            else:
                logger.warning(f"balance: {url} HTTP {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        
        
        logger.warning(f"balance: 查询异常 url={url} err={type(e).__name__}: {e}")

    return {"balance": None, "currency": "USD"}