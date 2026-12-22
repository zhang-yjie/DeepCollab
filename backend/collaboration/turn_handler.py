"""collaboration/turn_handler.py — 注册 collaboration 轮次处理器。"""

from __future__ import annotations

from backend.skill_engine.handlers import register_turn_handler
from backend.collaboration.skill_turn import run_skill_chat_turn

register_turn_handler("collaboration", run_skill_chat_turn)
