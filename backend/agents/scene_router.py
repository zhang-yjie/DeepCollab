"""场景路由器 — 场景 = 系统提示词注入载体；场景选择权完全交给用户。

- 场景绑定/切换仅由用户手动完成：新建会话选场景、项目场景继承、
  顶栏 ScenePicker 显式切换（PUT /api/conversations/{id}/expertise → switch_scene）。
- 自动识别（关键词规则 / LLM 分类 / 后台补判）与自动切换均已退役（v3.41+），
  本模块不包含任何自动识别场景的入口。
- 保留内容：场景元数据（SCENE_META）、「场景 → 思考档位/阅读策略」绑定解析
  （resolve_scene_reasoning_effort / resolve_reading_strategy）与场景配置合并
  视图（load_scene_prompts），供 build_messages 提示词注入与工具解析使用。
- skill 机制已退役（v3.63）：场景 → skill 绑定解析（resolve_scene_skill /
  resolve_session_skill）随之删除，认知引导由 cognitive_hints 承载。
"""
import logging

logger = logging.getLogger(__name__)











SCENE_META = {
    "软件开发": {"expertise": ["programming"],     "reasoning_effort": "max", "reading_strategy": "code_map"},
    "文学创作": {"expertise": ["writing"],         "reasoning_effort": "max", "reading_strategy": "story_bible"},
    "文档整理": {"expertise": ["office"],          "reasoning_effort": "high", "reading_strategy": "notes_cards"},
    "头脑风暴": {"expertise": ["brainstorming"],   "reasoning_effort": "max", "reading_strategy": "rolling_memo"},
    "知识充电": {"expertise": ["deep-learning"],   "reasoning_effort": "max", "reading_strategy": "progressive"},
    "知识问答": {"expertise": ["encyclopedia"],    "reasoning_effort": "low", "reading_strategy": "fallback"},
    "系统优化": {"expertise": ["system-optimization"], "reasoning_effort": "max", "reading_strategy": "code_map"},
}



LEGACY_SCENE_ALIASES = {
    "商务办公": "文档整理",
    "阅读学习": "知识充电",
}


def _normalize_scene(name: str) -> str:
    """读取侧场景名归一（迭代 10 v3.15）：旧名别名 → 新名，新名原样返回。

    挂在读取解析层（resolve_scene_reasoning_effort / resolve_reading_strategy
    入口），存量会话 conversations.expertise 里的旧名下次交互自动按新名绑定，
    不迁移数据。
    """
    if not name:
        return name
    return LEGACY_SCENE_ALIASES.get(name, name)


def expertise_to_scene(tag: str) -> str:
    """领域标签（programming/writing）反查场景名；非标签原样返回空串。

    收敛点（D1）：main.py / fsm.py 各自的 _expertise_to_scene 已并入此唯一实现。
    """
    if not tag:
        return ""
    for scene, meta in SCENE_META.items():
        if tag in (meta.get("expertise") or []):
            return scene
    return ""


CODE_EXPERTISE = frozenset({"programming", "system-optimization"})


def is_code_expertise(tag: str) -> bool:
    """是否软件开发类场景（软件开发 + 系统优化，v3.88 用户拍板：两场景同属代码类）。

    conversations.expertise 存量两种表示：内置英文 key（programming /
    system-optimization，创建路径写入）与中文场景名（软件开发 / 系统优化，
    switch_scene 手动切换路径写入），两者都识别；未知/空值 → False。
    供 debug_test 工具门禁（注入层 + 执行层）使用，默认故障关闭。
    """
    if not tag:
        return False
    tag = str(tag).strip()
    if tag in CODE_EXPERTISE:
        return True
    name = _normalize_scene(tag)
    meta = SCENE_META.get(name)
    if not meta:
        return False
    return bool(set(meta.get("expertise") or []) & CODE_EXPERTISE)



SCENE_NAMES = {
    "programming": "软件开发",
    "writing": "文学创作",
    "office": "整理文档",
    "encyclopedia": "百科问答",
    "deep-learning": "知识充电",
    "brainstorming": "头脑风暴",
    "system-optimization": "系统优化",
}
BUILTIN_SCENE_KEYS = tuple(SCENE_NAMES)


def _read_expertise_md(key: str) -> str:
    """读内置场景提示词文件正文（去 frontmatter）；缺失/异常返回空串。"""
    import os

    base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "prompts", "expertise")
    path = os.path.join(base, f"{key}.md")
    try:
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
        if txt.startswith("---"):
            end = txt.find("---", 3)
            if end > 0:
                return txt[end + 3:].strip()
        return txt.strip()
    except Exception:
        return ""


def load_scene_prompts(config: dict | None = None) -> dict:
    """场景配置合并视图：内置 7 场景（默认提示词 = prompts/expertise/*.md 正文，
    当前阶段允许用户覆盖编辑，覆盖值存 config.scenes）+ 自定义场景（config.scenes 非内置 key）。

    返回 {key: {"name": 场景名, "builtin": bool, "system_prompt": 提示词}}。
    注入方（build_messages）按会话 expertise 标签取 system_prompt。
    """
    scenes: dict = {}
    for key in BUILTIN_SCENE_KEYS:
        scenes[key] = {
            "name": SCENE_NAMES[key],
            "builtin": True,
            "system_prompt": _read_expertise_md(key),
        }
    user_scenes = (config or {}).get("scenes") or {}
    if isinstance(user_scenes, dict):
        for key, sc in user_scenes.items():
            if not isinstance(sc, dict):
                continue
            if key in scenes:
                
                if sc.get("system_prompt"):
                    scenes[key]["system_prompt"] = str(sc["system_prompt"])
                if sc.get("name"):
                    scenes[key]["name"] = str(sc["name"])
            else:
                
                scenes[key] = {
                    "name": str(sc.get("name") or key),
                    "builtin": False,
                    "system_prompt": str(sc.get("system_prompt") or ""),
                }
    return scenes


def resolve_reading_strategy(scene: str, cfg: dict | None = None, user_message: str = "") -> str:
    """场景 → 大文档阅读策略解析（迭代 10 v3.15，§3.4 映射表）。

    - 默认 = SCENE_META.reading_strategy 单值绑定（一对一不冲突）；
    - 意图关键词消歧（0 LLM）：知识充电场景下用户消息命中动作词
      （整理/汇总/综述/梳理/归档）→ 改用 notes_cards，否则 progressive；
    - 优先级：用户显式指定（config.reading 无该键，由 read_document 工具参数覆盖）
      > 意图关键词 > 场景默认绑定；
    - 未知场景/未注册 → 配置 default_strategy（fallback）。
    """
    scene = _normalize_scene(scene)
    strategy = SCENE_META.get(scene, {}).get("reading_strategy", "")
    if scene == "知识充电":
        intent = (user_message or "").lower()
        action_words = ("整理", "汇总", "综述", "梳理", "归档")
        if any(w in intent for w in action_words):
            strategy = "notes_cards"
    if not strategy:
        default_strategy = ((cfg or {}).get("reading") or {}).get("default_strategy", "fallback")
        strategy = default_strategy or "fallback"
    return strategy


def resolve_scene_reasoning_effort(scene: str, cfg: dict | None = None) -> str:
    """场景 → 思考档位解析：config.reasoning_mapping（前端可改）优先，其次场景默认档位。

    reasoning_mapping 键为场景名（如 "编程"）。返回档位（none/low/high/max）或空串。
    空串 = 不干预（由上层按兜底规则决定，如未识别场景统一 high）。
    """
    if not scene:
        return ""
    scene = _normalize_scene(scene)
    mapping = (cfg or {}).get("reasoning_mapping") or {}
    if isinstance(mapping, dict):
        mapped = mapping.get(scene)
        if mapped:
            return str(mapped)
    return SCENE_META.get(scene, {}).get("reasoning_effort", "")

