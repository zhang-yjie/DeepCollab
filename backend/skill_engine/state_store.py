"""skill_engine/state_store.py — 用户技能禁用清单持久化（skills_state.json）。

禁用是便利功能而非安全边界：文件损坏时备份 .bad 并按空集处理，不阻断应用启动。
"""

from __future__ import annotations

import json
import os


class SkillStateStore:
    """skills_state.json 读写：disabled 清单；原子写（临时文件 + os.replace）。"""

    def __init__(self, path: str) -> None:
        self.path = path

    def load_disabled(self) -> tuple[set[str], str]:
        """返回 (禁用 id 集合, 错误信息)。文件缺失 → 空集；损坏 → 备份 .bad + 空集。"""
        if not os.path.isfile(self.path):
            return set(), ""
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("顶层必须是 JSON 对象")
            raw = data.get("disabled", [])
            if not isinstance(raw, list):
                raise ValueError("disabled 必须是字符串数组")
            disabled = {str(x) for x in raw if isinstance(x, str) and x}
        except (OSError, ValueError) as e:
            backup = ""
            try:
                backup = self.path + ".bad"
                os.replace(self.path, backup)
            except OSError:
                pass
            detail = f"已备份到 {backup}" if backup else "备份失败（原文件保留）"
            return set(), f"技能状态文件损坏，按空集处理，{detail}: {e}"
        return disabled, ""

    def save_disabled(self, disabled: set[str]) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"disabled": sorted(disabled)}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
