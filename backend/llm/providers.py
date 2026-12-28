"""LLM provider registry — 内置 provider 预设与查找工具。

本模块封装“有哪些 provider、各自的 base_url / model 列表”这一知识，
不感知“角色”与“会话”概念。
"""





def _thinking_map(efforts) -> dict:
    """内置模型推理档位格式：none=关闭思考，low/high/max=enabled + reasoning_effort。"""
    out = {}
    for e in efforts:
        if e == "none":
            out[e] = {"thinking": {"type": "disabled"}}
        else:
            out[e] = {"thinking": {"type": "enabled"}, "reasoning_effort": e}
    return out


def _thinking_toggle_map(efforts) -> dict:
    """只有开/关二值（官方无 reasoning_effort 分级）：none=disabled，其余=enabled。"""
    return {
        e: {"thinking": {"type": "disabled" if e == "none" else "enabled"}}
        for e in efforts
    }


def _flat_effort_map(efforts) -> dict:
    """顶层扁平 reasoning_effort=<档位>（opencode 网关）。"""
    return {e: {"reasoning_effort": e} for e in efforts}


_BUILTIN_PROVIDERS = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "builtin": True,
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "api_format": "chat_completions",
        "models": [
            {"name": "deepseek-v4-flash", "label": "DeepSeek V4 Flash", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _thinking_map(("none", "low", "high", "max"))},
            {"name": "deepseek-v4-pro", "label": "DeepSeek V4 Pro", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _thinking_map(("none", "low", "high", "max"))},
        ],
    },

    {
        "id": "zhipu",
        "name": "GLM",
        "builtin": True,
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "",
        "api_format": "chat_completions",
        "models": [
            {"name": "glm-5.3-flash", "label": "GLM 5.3 Flash", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _thinking_map(("low", "high", "max"))},
            {"name": "glm-5.2", "label": "GLM 5.2", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _thinking_map(("none", "low", "high", "max"))},
            {"name": "glm-image", "label": "GLM Image（生图）", "capabilities": {"image_gen": True, "tool_calling": False}},
        ],
    },

    {
        "id": "mimo",
        "name": "Mimo",
        "builtin": True,
        "base_url": "https://api.xiaomimimo.com/v1",
        "api_key": "",
        "api_format": "chat_completions",
        "models": [
            {"name": "mimo-v2.6-flash", "label": "Mimo V2.6 Flash", "capabilities": {"image_gen": False, "tool_calling": True}, "pricing": {"input": 1.0, "output": 2.0, "cached_input": 0.02}, "thinking_map": _thinking_toggle_map(("none", "low", "high", "max"))},
            {"name": "mimo-v2.6-pro", "label": "Mimo V2.6 Pro", "capabilities": {"image_gen": False, "tool_calling": True}, "pricing": {"input": 3.0, "output": 6.0, "cached_input": 0.025}, "thinking_map": _thinking_toggle_map(("none", "low", "high", "max"))},
            {"name": "mimo-v2.6-pro-ultraspeed", "label": "Mimo V2.6 Pro UltraSpeed", "capabilities": {"image_gen": False, "tool_calling": True}, "pricing": {"input": 30.0, "output": 60.0, "cached_input": 0.25}, "thinking_map": _thinking_toggle_map(("none", "low", "high", "max"))},
        ],
    },

    {
        "id": "opencode-go",
        "name": "OpenCode Go",
        "builtin": True,
        "base_url": "https://opencode.ai/zen/go/v1",
        "api_key": "",
        "api_format": "chat_completions",
        "models": [
            {"name": "deepseek-v4-flash", "label": "DeepSeek V4 Flash", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _flat_effort_map(("none", "low", "high", "max"))},
            {"name": "deepseek-v4-pro", "label": "DeepSeek V4 Pro", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _flat_effort_map(("none", "low", "high", "max"))},
            {"name": "glm-5.2", "label": "GLM 5.2", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _flat_effort_map(("high", "max"))},
            {"name": "glm-5.1", "label": "GLM 5.1", "capabilities": {"image_gen": False, "tool_calling": True}, "thinking_map": _flat_effort_map(("none", "low", "high"))},
        ],
    },
]


def get_builtin_providers() -> list[dict]:
    """返回内置 provider 预设的深拷贝。"""
    import json
    return json.loads(json.dumps(_BUILTIN_PROVIDERS))


VISION_FALLBACK_ROLE = "subtask"


def role_multimodal_enabled(cfg: dict | None, role: str = VISION_FALLBACK_ROLE) -> bool:
    """角色是否显式开启多模态：只认 roles[role].multimodal is True（不看模型 capabilities）。"""
    roles = (cfg or {}).get("roles") or {}
    role_cfg = roles.get(role) if isinstance(roles, dict) else None
    return isinstance(role_cfg, dict) and role_cfg.get("multimodal") is True


def resolve_vision_fallback(
    cfg: dict | None,
    overrides: dict | None = None,
    role: str = VISION_FALLBACK_ROLE,
) -> tuple[str, str, str, str, str] | None:
    """识图降级凭证：临时工（subtask）角色绑定的模型。

    用户拍板（2026-09 第 4 轮）：识图不再固定走内置 mimo——
    roles[role].multimodal 显式 True 才可识图，未勾选 / 显式 False / 角色未配置
    一律返回 None（图片不交给任何模型，由调用方提示用户）；
    provider_id/model 跟随会话级 role_overrides（协作面板按会话绑定）；
    无 model / 无 api_key / 无 base_url 时返回 None。
    返回 (model, api_key, base_url, api_format, provider_id)。
    """
    cfg = cfg or {}
    if not role_multimodal_enabled(cfg, role):
        return None
    model, key, base, fmt, pid = resolve_role_model_credentials(cfg, role, overrides)
    if not model or not key or not base:
        return None
    return model, key, base, fmt, pid


def find_provider(providers: list, pid: str) -> dict | None:
    """在 provider 列表中按 id 查找。"""
    for p in providers:
        if p.get("id") == pid:
            return p
    return None


def builtin_provider(pid: str) -> dict | None:
    """在内置 provider 预设中按 id 查找（D5：返回深拷贝，防止调用方污染内置预设）。"""
    import copy
    for p in _BUILTIN_PROVIDERS:
        if p["id"] == pid:
            return copy.deepcopy(p)
    return None


def provider_has_model(provider: dict, model_name: str) -> bool:
    """检查 provider 是否提供指定 model。"""
    if not provider or not model_name:
        return False
    for m in provider.get("models", []):
        if (m.get("name") if isinstance(m, dict) else m) == model_name:
            return True
    return False


def default_capabilities() -> dict:
    """新模型条目的默认 capabilities（端点不返回能力标注时的兜底）。

    只登记生图与工具调用；多模态能力一律由角色开关（roles[role].multimodal）
    决定，模型条目上不再带 vision 标注。
    """
    return {
        "image_gen": False,
        "tool_calling": True,
    }


def merge_model_lists(existing: list, fetched: list) -> list:
    """合并模型列表：保留现有条目（含 label/capabilities 富信息），追加拉取的新模型。

    按 name 去重；拉取项仅补 capabilities（缺失时用默认能力），不覆盖现有富信息。
    """
    out = []
    seen = set()
    for m in existing or []:
        if isinstance(m, dict) and m.get("name"):
            out.append(m)
            seen.add(m["name"])
    for m in fetched or []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        name = m["name"]
        if name in seen:
            continue
        item = dict(m)
        caps = item.get("capabilities") or default_capabilities()
        item["capabilities"] = caps
        out.append(item)
        seen.add(name)
    return out


def resolve_provider_credentials(
    providers: list,
    provider_id: str,
    model: str,
    fallback_api_key: str = "",
    fallback_base_url: str = "https://api.deepseek.com/v1",
    fallback_api_format: str = "chat_completions",
) -> tuple[str, str, str, str]:
    """纯 provider 侧凭证解析：给定 providers 列表 + provider_id + model，
    返回 (model, api_key, base_url, api_format)。

    api_format 是端点协议属性（chat_completions / responses），挂 provider 级；
    查不到时兜底到内置预设，再兜底到 fallback。
    不知道“角色”与“会话”，由 resolver 层负责拼装。
    """
    provider = find_provider(providers, provider_id)
    if provider is None:
        provider = builtin_provider(provider_id)
    if provider is None:
        provider = find_provider(_BUILTIN_PROVIDERS, "deepseek")
    api_key = (provider or {}).get("api_key", "") or fallback_api_key
    
    
    if api_key and api_key.strip().startswith("${"):
        from backend.config.providers import credential_resolver
        api_key = credential_resolver.resolve(api_key)
    base_url = (provider or {}).get("base_url", "") or fallback_base_url
    api_format = (provider or {}).get("api_format", "") or fallback_api_format
    return model, api_key, base_url, api_format


def resolve_main_model_credentials(cfg: dict | None) -> tuple[str, str, str, str, str]:
    """主角色（main）的模型凭证——后台 LLM 调用（摘要/事实提取）与主对话同源。

    复用主链路解析：roles.main.provider_id → providers 凭据（含 ${ENV} 凭证解析），
    兜底内置 deepseek。返回 (model, api_key, base_url, api_format, provider_id)。
    """
    return resolve_role_model_credentials(cfg, "main")


def resolve_role_model_credentials(cfg: dict | None, role: str = "main", overrides: dict | None = None) -> tuple[str, str, str, str, str]:
    """指定角色的模型凭证——roles[role].provider_id → providers 凭据（含 ${ENV} 凭证解析），
    兜底内置 deepseek。角色未配置时回退 main。返回 (model, api_key, base_url, api_format, provider_id)。

    overrides 为会话级角色覆盖（role_overrides）：provider_id/model 优先于全局配置。
    压缩链路（摘要/事实提取）传 role="worker"：跟随牛马角色当前配置的模型。
    """
    cfg = cfg or {}
    roles = cfg.get("roles", {}) or {}
    role_cfg = roles.get(role) or roles.get("main") or {}
    ov = (overrides or {}).get(role) or {}
    provider_id = str(ov.get("provider_id") or "").strip() or str(role_cfg.get("provider_id") or "deepseek")
    model = str(ov.get("model") or "").strip() or str(role_cfg.get("model") or "deepseek-v4-flash")
    model, api_key, base_url, api_format = resolve_provider_credentials(
        cfg.get("providers", []) or [],
        provider_id,
        model,
        fallback_api_key="",
        fallback_base_url="https://api.deepseek.com/v1",
        fallback_api_format="chat_completions",
    )
    return model, api_key, base_url, api_format, provider_id


def resolve_llm_credentials(cfg: dict | None, role: str = "main") -> tuple[str, str, str, str, str]:
    """后台 LLM 调用（摘要/事实提取）凭证：顶层 model/api_key/base_url 优先
    （特设配置/测试兼容），缺省回退指定角色（默认 main；压缩链路传 "worker"
    跟随牛马）providers 解析——
    保证与主对话同一凭证源，修复生产配置顶层 api_key 为空导致的后台调用失败。
    """
    cfg = cfg or {}
    model = str(cfg.get("model") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    base_url = str(cfg.get("base_url") or "").strip()
    if model and api_key and base_url:
        return model, api_key, base_url, "chat_completions", ""
    m, k, b, f, pid = resolve_role_model_credentials(cfg, role)
    return (model or m) or "deepseek-v4-flash", api_key or k, (base_url or b) or "https://api.deepseek.com/v1", f, pid
