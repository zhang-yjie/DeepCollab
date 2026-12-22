"""orchestration/handlers/analyze.py — 入口守卫（§3.2-§3.4）。

迭代 1 关键差异（相对 deep-agent）：
- 无声明轮（§12#15）：analyze 不再跑 declare_clarity 模糊度判定；
- 入口守卫机械强制为唯一兜底（附件超限/角色未开多模态等）；
- v3.63：判①/判② 已随模式机制退役（resolve_mode 删除）。

本模块的 entry_guard 为纯函数，可直接单测（0 LLM 调用验证）。
"""

import json
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)


def role_has_vision(
    cfg: Optional[dict] = None,
    role: str = "main",
) -> bool:
    """角色 role 是否具备多模态能力（该角色自己接收图片）。

    用户拍板（2026-09-30）：模型条目上不再登记 vision 标注，判定只看设置里的
    角色「多模态」开关——roles[role].multimodal 显式 True 即把图直接发给该角色
    当前绑定的模型（不做模型能力校验，用户明确要求）；未勾选 / 显式 False /
    角色未配置一律 False，图片由入口交开启多模态的临时工识图后文本注入。
    会话级覆盖只改 provider_id/model，不翻转本开关。

    识图降级走临时工角色（main.py 入口），vision_analyze 工具走评审员模型——
    两者均由调用方强制传图，不受本开关影响。
    """
    from backend.llm.providers import role_multimodal_enabled

    return role_multimodal_enabled(cfg, role)


def entry_guard(
    user_message: str,
    images: list,
    files: list,
    cfg: Optional[dict] = None,
    role: str = "main",
) -> tuple[bool, str]:
    """入口守卫：命中任一条件 → 强制 need_split=true（防大哥判断失误）。

    §3.4：消息超长（> force_split_msg_chars）/ 附件 > 1 / 文件 > 1。
    v3.27 新增：有图（≥1 张）+ 角色未开多模态 → 强制分步——图对模型不可见 =
    需求内容缺失信号（2026-08-08 事故：1 张截图 + deepseek-v4-flash，图被静默
    丢弃后模型看不到截图反复绕圈），必须抬进需求确认流程兜底。
    阈值语义 = 单条消息本身（与粒度守卫的需求上下文总和区分，§9.2 注释）。

    Returns:
        (need_split: bool, reason: str)  — 未命中时 reason 为空串
    """
    guards = (cfg or {}).get("guards", {}) or {}
    msg_chars = guards.get("force_split_msg_chars", 20000)
    max_att = guards.get("force_split_max_attachments", 1)
    max_files = guards.get("force_split_max_files", 1)

    if user_message and len(user_message) > msg_chars:
        return True, f"消息超长（{len(user_message)} > {msg_chars} 字符）"
    if len(images or []) > max_att:
        return True, f"附件数量超限（{len(images or [])} > {max_att}）"
    if images and not role_has_vision(cfg, role):
        return True, f"消息含图片且角色不支持多模态（{len(images)} 张，需确认/识图兜底）"
    if len(files or []) > max_files:
        return True, f"文件数量超限（{len(files or [])} > {max_files}）"
    return False, ""









def _extract_plan_json_span(text: str) -> str | None:
    """定位包含 "plan_list" 键的最小 JSON 对象段（向前/向后括号配对截取）。

    注意：`{` `}` 与 `[` `]` 都必须配对计数（plan_list 数组内的对象 } 不能
    误判为外层结束——否则截取出的 span 不完整导致 json.loads 失败）。
    """
    _OPEN = {"{": "}", "[": "]"}
    _CLOSE = {"}": "{", "]": "["}

    idx = text.find('"plan_list"')
    while idx != -1:
        start = -1
        depth = 0
        i = idx
        while i >= 0:
            ch = text[i]
            if ch in _CLOSE:
                depth += 1
            elif ch in _OPEN:
                if depth == 0:
                    start = i
                    break
                depth -= 1
            i -= 1
        if start >= 0:
            depth = 0
            
            
            j = start
            end = -1
            while j < len(text):
                ch = text[j]
                if ch in _OPEN:
                    depth += 1
                elif ch in _CLOSE:
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
                j += 1
            if end > start:
                return text[start : end + 1]
        idx = text.find('"plan_list"', idx + 1)
    return None


def extract_plan_list(text: str) -> list[dict]:
    """从模型文本中提取 plan_list（JSON 数组）。

    兼容三种形态：
    1. 独立 JSON：{"plan_list": [{"id":1,"step":"...","verifiable":"..."}]}
    2. 代码块围栏 ```json ... ```
    3. 文本中嵌入的 JSON 片段（v3.60：括号配对精确截取，混有其它 JSON 不受干扰）

    失败返回 []（调用方按 0 步处理，配合 need_split 下限升计划）。
    """
    if not text:
        return []
    candidates = []
    
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text):
        candidates.append(m.group(1))
    
    span = _extract_plan_json_span(text)
    if span:
        candidates.append(span)
    
    candidates.append(text)

    for cand in candidates:
        try:
            data = json.loads(cand.strip())
        except Exception:
            continue
        lst = data.get("plan_list") if isinstance(data, dict) else data
        if isinstance(lst, list) and lst:
            normalized = []
            for i, item in enumerate(lst):
                if isinstance(item, str):
                    normalized.append({
                        "id": i + 1, "step": item, "verifiable": "",
                        "tests": [], "done": False,
                    })
                elif isinstance(item, dict):
                    normalized.append({
                        "id": item.get("id", i + 1),
                        "step": item.get("step") or item.get("title") or str(item),
                        "verifiable": item.get("verifiable", ""),
                        "tests": [str(t).strip() for t in (item.get("tests") or []) if str(t).strip()],
                        "done": bool(item.get("done", False)),
                    })
            if normalized:
                return normalized
    return []
