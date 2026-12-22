"""LLM module — provider registry, protocol client, pricing, balance.

本模块封装与大模型供应商交互的全部底层知识：
有哪些 provider、各自的 base_url / model、怎么连、怎么调、花多少钱。
不感知“角色”与“会话”。
"""

from backend.llm.providers import (
    get_builtin_providers,
    find_provider,
    builtin_provider,
    provider_has_model,
    resolve_provider_credentials,
)
from backend.llm.client import LLMManager
from backend.llm.pricing import MODEL_PRICING
from backend.llm.balance import query_balance

__all__ = [
    "get_builtin_providers",
    "find_provider",
    "builtin_provider",
    "provider_has_model",
    "resolve_provider_credentials",
    "LLMManager",
    "MODEL_PRICING",
    "query_balance",
]