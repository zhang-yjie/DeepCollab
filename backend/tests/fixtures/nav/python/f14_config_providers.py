"""backend/config/providers.py — 配置敏感段（14 号 §3.4 阶段 6 重构先手）。

从 config/__init__.py 拆出与凭证相关的处理：
- CredentialResolver（享元）：`${VAR}` 环境变量凭证解析，解析失败 fail-open
  （空值 + 警告，不抛异常——缺失时由调用方/API 层兜底提示）；
- mask_api_key / is_masked_key：密钥掩码与还原检测（迁移自 __init__.py）。

拆分原则：__init__.py 保留公开 API 组装（load_config/save_config 行为锁定），
敏感段处理集中在本模块（单一职责 + 凭证逻辑零散落点收敛）。
"""

import logging
import os
import re
from typing import Optional

logger = logging.getLogger("config.providers")


_VAR_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")




MASKED_KEY_MARK = "****"


def mask_api_key(key: str) -> str:
    """api_key 掩码：露前 4 + 后 4 位，中间 ****；空值原样返回。"""
    k = str(key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return MASKED_KEY_MARK + k[-2:]
    return k[:4] + MASKED_KEY_MARK + k[-4:]


def is_masked_key(key) -> bool:
    """判断是否掩码值（含 **** 标记）。真实 API key 字符集不含该序列。"""
    return MASKED_KEY_MARK in str(key or "")




class CredentialResolver:
    """凭证变量解析器（享元：解析结果缓存，进程内单例共享）。

    - 支持 `plain-key` 与 `${ENV_VAR}` 两种形态（${VAR} 从环境变量实时读，
      与既有「每次调用读 env」语义一致——数据安全评审：api_key 不落内存常驻）；
    - 解析失败 fail-open：返回空串 + warning 日志（不抛异常，不阻塞主流程）；
    - 显式 `resolve_now` 可强制跳过缓存（保存配置时校验真实值用）。
    """

    def __init__(self) -> None:
        self._cache: dict[str, str] = {}

    def resolve(self, raw: str, *, resolve_now: bool = False) -> str:
        """解析一个凭证值：${VAR} → env；明文原样返回；缓存命中直接返回。

        fail-open：环境变量缺失/空 → 返回 ""（调用方兜底：如提供商配置校验提示）。
        """
        if not isinstance(raw, str) or not raw:
            return ""
        m = _VAR_RE.match(raw.strip())
        if not m:
            return raw  
        var = m.group(1)
        if not resolve_now and var in self._cache:
            return self._cache[var]
        value = os.environ.get(var, "")
        if not value:
            logger.warning("config: 凭证环境变量 %s 未设置（fail-open 空值）", var)
            return ""
        self._cache[var] = value
        return value

    def invalidate(self, var: Optional[str] = None) -> None:
        """清缓存（全部或单变量；保存配置后调用，保证下次读到新 env）。"""
        if var is None:
            self._cache.clear()
        else:
            self._cache.pop(var, None)

    def resolve_providers(self, providers: list) -> list:
        """批量解析 providers 列表（api_key 字段），返回解析后的新列表（不改原列表）。"""
        out = []
        for p in providers or []:
            item = dict(p)
            raw = item.get("api_key", "")
            if raw:
                item["api_key"] = self.resolve(str(raw))
            out.append(item)
        return out



credential_resolver = CredentialResolver()
