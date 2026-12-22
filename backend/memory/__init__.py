"""Memory module — 消息存储、会话元数据、压缩策略。

从 backend.core.memory 迁移而来，职责不变。
消息存储支持 role 字段标记发言角色（为多角色对话扩展预留）。
"""

from backend.memory.store import MemoryManager, _estimate_tokens

__all__ = ["MemoryManager", "_estimate_tokens"]