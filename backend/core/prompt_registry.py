import os
import re
import json
from dataclasses import dataclass, field
from functools import lru_cache


@dataclass
class PromptFragment:
    name: str
    tags: list[str]
    version: int
    description: str
    content: str


ASSEMBLED_CACHE_MAXSIZE = 128




ROLE_NAME_DEFAULTS = {
    "main": "大哥",
    "expert": "专家",
    "worker": "牛马",
    "subtask": "临时工",
    "inspector": "评审员",
}
_ROLE_PLACEHOLDER_RE = re.compile(r"\{role:([a-z_]+)\}")
_ROLE_ROSTER_TOKEN = "{role_roster}"


def role_display_name(key: str, config: dict | None = None) -> str:
    """角色显示名唯一权威源：config.roles[key].name 优先，回退默认中文名。

    所有面向模型上下文的角色称呼（历史消息包裹、协作角色包裹、工具描述）都必须
    走本函数，否则用户改过的角色名在模型侧不可见（2026-10 问题：界面显示「美食家」
    而模型只认识「评审员」）。"""
    k = str(key or "").strip()
    if not k:
        return ""
    roles = ((config or {}).get("roles") or {}) if isinstance(config, dict) else {}
    entry = roles.get(k) if isinstance(roles, dict) else None
    cfg_name = entry.get("name") if isinstance(entry, dict) else None
    if isinstance(cfg_name, str) and cfg_name.strip():
        return cfg_name.strip()
    return ROLE_NAME_DEFAULTS.get(k, k)


def role_roster(config: dict | None = None) -> str:
    """当前角色显示名清单（key 与名对照），供系统提示动态注入。"""
    return "、".join(
        f"{role_display_name(k, config)}({k})" for k in ROLE_NAME_DEFAULTS
    )


def substitute_role_names(text: str, config: dict | None = None) -> str:
    """把文本中的 `{role:<key>}` 占位符替换为角色名（config.roles[key].name 优先）。

    未配置 name / 角色不存在 → 回退默认中文名（ROLE_NAME_DEFAULTS）；占位符缺失
    时原文返回（幂等）。供 personas 提示词注入（主对话 assemble + 子会话组装）。
    """
    if not text:
        return text
    if _ROLE_ROSTER_TOKEN in text:
        text = text.replace(_ROLE_ROSTER_TOKEN, role_roster(config))
    if "{role:" not in text:
        return text
    return _ROLE_PLACEHOLDER_RE.sub(
        lambda m: role_display_name(m.group(1), config), text
    )


def substitute_role_names_deep(obj, config: dict | None = None):
    """递归替换嵌套结构（工具 schema）里的角色名占位符，返回新对象不改原值。"""
    if isinstance(obj, str):
        return substitute_role_names(obj, config)
    if isinstance(obj, dict):
        return {k: substitute_role_names_deep(v, config) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute_role_names_deep(v, config) for v in obj]
    return obj


def role_chinese_think_enabled(config: dict | None, role: str = "main") -> bool:
    """该角色是否注入 language-core 语言策略（按角色的「中文思考」开关）。

    roles[role].chinese_think 显式布尔为唯一权威（前端设置面板勾选值）；
    缺省（旧配置未落盘该字段）走 DEFAULT_CHINESE_THINK 角色默认表，未知角色默认开。
    """
    from backend.config import DEFAULT_CHINESE_THINK

    roles = ((config or {}).get("roles") or {}) if isinstance(config, dict) else {}
    role_cfg = roles.get(role) or {}
    if isinstance(role_cfg, dict) and isinstance(role_cfg.get("chinese_think"), bool):
        return role_cfg["chinese_think"]
    return bool(DEFAULT_CHINESE_THINK.get(role, True))


class PromptRegistry:
    def __init__(self, prompts_dir: str | None = None):
        self._fragments: dict[str, PromptFragment] = {}
        
        
        
        self._by_kind: dict[str, dict[str, PromptFragment]] = {}
        self._assemble_cache: dict[str, str] = {}
        self._prompts_dir = prompts_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts"
        )
        self._load_all()

    def _load_all(self):
        for subdir in ("expertise", "core", "personas", "guides"):
            dir_path = os.path.join(self._prompts_dir, subdir)
            if not os.path.isdir(dir_path):
                continue
            
            
            for dirpath, _, fnames in os.walk(dir_path):
                for fname in sorted(fnames):
                    if not fname.endswith(".md"):
                        continue
                    path = os.path.join(dirpath, fname)
                    fragment = self._parse_file(path)
                    if fragment:
                        self._fragments[fragment.name] = fragment
                        self._by_kind.setdefault(subdir, {})[fragment.name] = fragment

    def _parse_file(self, path: str) -> PromptFragment | None:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
        if not fm_match:
            return None
        try:
            fm = fm_match.group(1)
            meta = {}
            for line in fm.strip().split("\n"):
                if ":" in line:
                    key, _, val = line.partition(":")
                    key = key.strip()
                    val = val.strip()
                    if val.startswith("[") and val.endswith("]"):
                        val = [v.strip().strip('"').strip("'") for v in val[1:-1].split(",")]
                    elif val.startswith('"') and val.endswith('"'):
                        val = val[1:-1]
                    elif val.isdigit():
                        val = int(val)
                    meta[key] = val
            content = text[fm_match.end():].strip()
            
            
            
            name = os.path.splitext(os.path.basename(path))[0]
            return PromptFragment(
                name=name,
                tags=meta.get("tags", []),
                version=meta.get("version", 1),
                description=meta.get("description", ""),
                content=content,
            )
        except Exception:
            return None

    def get(self, name: str) -> PromptFragment | None:
        return self._fragments.get(name)

    def get_expertise(self, name: str) -> PromptFragment | None:
        """按 expertise 命名空间获取，与同名 skill 互不影响。"""
        return self._by_kind.get("expertise", {}).get(name)

    def get_persona(self, name: str) -> PromptFragment | None:
        """按 personas 命名空间获取角色人设（与 guides/skill 同名文件互不影响）。"""
        return self._by_kind.get("personas", {}).get(name)

    @property
    def prompts_dir(self) -> str:
        return self._prompts_dir

    def list_expertise(self) -> list[str]:
        return [
            name for name, f in self._fragments.items()
            if os.path.exists(os.path.join(self._prompts_dir, "expertise", f"{name}.md"))
        ]

    def get_guide(self, name: str) -> PromptFragment | None:
        """按 guides 命名空间获取（v3.60：模型引导文案文件化——话事人引导/头脑风暴/
        识图提示词等从代码抽离到 backend/prompts/guides/*.md，改文案不再改代码）。"""
        return self._by_kind.get("guides", {}).get(name)

    def _cache_key(self, tags: tuple[str, ...], persona: str = "", include_language: bool = True) -> str:
        """缓存键。

        注意：必须保留 tags 顺序（assemble 按传入顺序拼接），不能用 sorted()，
        否则 ['writing','programming'] 与 ['programming','writing'] 会命中同一缓存返回错误顺序。
        """
        return f"{persona}|{'lang' if include_language else 'nolang'}|" + "+".join(tags)

    def assemble(self, *tags: str, persona: str = "", include_language: bool = True) -> str:
        """按顺序组装 system prompt：system-core → security-core → language-core → expertise → persona。"""
        if not tags and not persona:
            core = self.get("system-core")
            sec = self.get("security-core")
            lang = self.get("language-core") if include_language else None
            parts = []
            if core:
                parts.append(core.content)
            if sec:
                parts.append(sec.content)
            if lang:
                parts.append(lang.content)
            return "\n\n".join(parts)
        key = self._cache_key(tags, persona, include_language)
        cached = self._assemble_cache.get(key)
        if cached:
            return cached
        parts = []
        core = self.get("system-core")
        if core:
            parts.append(core.content)
        
        sec = self.get("security-core")
        if sec:
            parts.append(sec.content)
        
        if include_language:
            lang = self.get("language-core")
            if lang:
                parts.append(lang.content)

        for tag in tags:
            f = self.get_expertise(tag)
            if f:
                parts.append(f.content)
        
        if persona:
            pf = self.get_persona(persona)
            if pf and pf.content.strip():
                parts.append(pf.content)
        result = "\n\n".join(parts)
        if len(self._assemble_cache) >= ASSEMBLED_CACHE_MAXSIZE:
            self._assemble_cache.clear()
        self._assemble_cache[key] = result
        return result

    def assemble_system(self, *tags: str, persona: str = "", include_language: bool = True) -> str:
        """assemble() 的显式别名：仅组装 system prompt 层。"""
        return self.assemble(*tags, persona=persona, include_language=include_language)

    def reload(self):
        self._assemble_cache.clear()
        self._fragments.clear()
        self._by_kind.clear()
        self._load_all()


_registry: PromptRegistry | None = None


def get_registry() -> PromptRegistry:
    global _registry
    if _registry is None:
        _registry = PromptRegistry()
    return _registry


def get_personas_dir() -> str:
    """角色人设文件目录（backend/prompts/personas），供设置面板读写接口使用。"""
    return os.path.join(get_registry().prompts_dir, "personas")


def get_guide_content(name: str) -> str:
    """读取 guides 命名空间下的模型引导文案（v3.60）。

    缺失/解析失败返回空串（调用方回退内置常量）。进程启动时加载一次，
    改文件后重启后端生效；registry 为模块级单例，读取为 dict 查询零 IO。
    """
    try:
        frag = get_registry().get_guide(name)
        if frag and frag.content.strip():
            return frag.content
    except Exception:
        pass
    return ""


_ENV_GUIDE_BY_PLATFORM = {
    "win32": "command-env-win32",
    "linux": "command-env-linux",
    "darwin": "command-env-darwin",
}


def get_platform_command_guide() -> str:
    """按 sys.platform 返回命令执行环境引导（guides/env/command-env-<platform>.md）。

    主对话（_inject_platform_env_guide，fsm.py）与子会话（subtask_tool.py）
    两处共用同一平台引导（§4.x 两处复用抽公共方法）。缺失/平台未匹配 → 空串。
    """
    import sys

    return get_guide_content(_ENV_GUIDE_BY_PLATFORM.get(sys.platform, ""))
