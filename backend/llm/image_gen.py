"""llm/image_gen.py — 生图端点路由解析（用户拍板 2026-09 第 5 轮：不做兜底）。

路由规则（v3.100 独立生图配置优先）：
1. config.image_gen.source=custom 且供应商/地址/密钥/模型齐备 → 用独立生图配置；
2. 否则回落到「当前角色（默认 main，含会话级 role_overrides 覆盖）所属供应商」的
   生图模型（capabilities.image_gen=true 或 provider 级 image_gen 配置）；
3. 两条都不可用 → ImageGenUnavailable，不跨供应商兜底。

生图是独立 API（/images/generations），与对话模型是否 vision 无关，故不再以
role_has_vision 作准入条件；本模块只解析"用哪个端点/密钥/模型"，不发起网络请求（工具层负责）。
"""

import logging

from backend.llm.providers import builtin_provider, find_provider

logger = logging.getLogger(__name__)


class ImageGenUnavailable(RuntimeError):
    """无可用生图端点/凭据。"""


def _resolve_key(key: str) -> str:
    """${ENV} 凭证解析（对齐 resolve_provider_credentials）。"""
    key = (key or "").strip()
    if key.startswith("${"):
        try:
            from backend.config.providers.credential_resolver import resolve

            return resolve(key) or ""
        except Exception:
            return ""
    return key


def _provider_image_gen_model(provider: dict | None) -> str:
    """provider 的生图模型名：provider 级 image_gen 配置优先，其次扫描模型
    capabilities.image_gen=true；无则空串。"""
    if not isinstance(provider, dict):
        return ""
    ig = provider.get("image_gen")
    if isinstance(ig, dict) and str(ig.get("model") or "").strip():
        return str(ig["model"]).strip()
    if isinstance(ig, str) and ig.strip():
        return ig.strip()
    for m in provider.get("models") or []:
        if isinstance(m, dict) and ((m.get("capabilities") or {}).get("image_gen")):
            name = str(m.get("name") or "").strip()
            if name:
                return name
    return ""


def _session_overrides() -> dict:
    """会话级角色覆盖（主动装载：turn 缓存为空时查库并缓存）；无请求上下文时返回空。"""
    try:
        from backend.core.context import session_role_overrides

        return session_role_overrides()
    except Exception:
        return {}


def _role_provider(cfg: dict, role: str, overrides: dict | None = None) -> tuple[str, dict | None]:
    """角色有效供应商：会话级 role_overrides[role].provider_id 优先于 roles[role]。

    返回 (provider_id, provider 或 None)；角色未绑定供应商时返回 ("", None)。
    """
    role_cfg = (cfg.get("roles") or {}).get(role) or {}
    ov = (overrides or {}).get(role) or {}
    pid = str(ov.get("provider_id") or "").strip() or str(role_cfg.get("provider_id") or "").strip()
    if not pid:
        return "", None
    provider = find_provider(cfg.get("providers") or [], pid)
    if provider is None:
        provider = builtin_provider(pid)
    return pid, provider


def _try_provider(provider: dict | None, source: str) -> tuple[str, str, str, str] | None:
    model = _provider_image_gen_model(provider)
    if not model:
        return None
    key = _resolve_key((provider or {}).get("api_key") or "")
    base = str((provider or {}).get("base_url") or "").strip()
    if not key or not base:
        return None
    return base.rstrip("/"), key, model, source


def _image_gen_cfg(cfg: dict) -> dict:
    ig = cfg.get("image_gen") if isinstance(cfg, dict) else None
    return ig if isinstance(ig, dict) else {}


def _custom_target(cfg: dict) -> tuple[str, str, str, str] | None:
    ig = _image_gen_cfg(cfg)
    if str(ig.get("source") or "custom") != "custom":
        return None
    pid = str(ig.get("provider_id") or "").strip()
    provider = find_provider(cfg.get("providers") or [], pid) if pid else None
    if provider is None and pid:
        provider = builtin_provider(pid)
    provider = provider if isinstance(provider, dict) else {}
    base = str(ig.get("base_url") or "").strip() or str(provider.get("base_url") or "").strip()
    key = _resolve_key(str(ig.get("api_key") or "")) or _resolve_key(str(provider.get("api_key") or ""))
    model = str(ig.get("model") or "").strip() or _provider_image_gen_model(provider)
    if not base or not key or not model:
        return None
    return base.rstrip("/"), key, model, "custom"


def _float_or(value, default: float, floor: float) -> float:
    try:
        return max(floor, float(value))
    except (TypeError, ValueError):
        return default


def resolve_image_gen_config(
    cfg: dict | None,
    role: str = "main",
    overrides: dict | None = None,
) -> dict:
    cfg = cfg or {}
    ig = _image_gen_cfg(cfg)
    hit = _custom_target(cfg)
    if hit is None:
        if overrides is None:
            overrides = _session_overrides()
        pid, provider = _role_provider(cfg, role, overrides)
        hit = _try_provider(provider, f"provider:{role}")
        if hit is None:
            raise ImageGenUnavailable(
                "未配置生图模型：设置「生图模型」中的独立配置不完整（需供应商/地址/密钥/模型齐备），"
                f"当前角色所属供应商（{pid or '未配置'}）也未配置生图模型或 API Key——"
                "请补全独立生图配置，或为该供应商添加生图模型（模型条目勾选「生图」能力）后重试。"
            )
    base, key, model, source = hit
    a = ig.get("async") if isinstance(ig.get("async"), dict) else {}
    quality = str(ig.get("quality") or "").strip()
    wm = ig.get("watermark")
    return {
        "base_url": base,
        "api_key": key,
        "model": model,
        "source": source,
        "mode": "async" if str(ig.get("mode") or "sync") == "async" else "sync",
        "size": str(ig.get("size") or "").strip() or "1280x1280",
        "quality": quality if quality in ("hd", "standard") else "",
        "watermark": wm if isinstance(wm, bool) else None,
        "poll_interval_s": _float_or(a.get("poll_interval_s"), 2.0, 0.0),
        "timeout_s": _float_or(a.get("timeout_s"), 180.0, 1.0),
    }


def resolve_image_gen_target(
    cfg: dict | None,
    role: str = "main",
    overrides: dict | None = None,
) -> tuple[str, str, str, str]:
    """按生图路由解析端点。返回 (base_url, api_key, model, source)；

    overrides 为会话级角色覆盖（缺省读 turn 内 role_overrides 缓存）；
    独立配置与角色供应商都不可用时抛 ImageGenUnavailable（message 面向模型/用户可读）。
    """
    t = resolve_image_gen_config(cfg, role, overrides)
    return t["base_url"], t["api_key"], t["model"], t["source"]


def image_gen_endpoint(base_url: str) -> str:
    return base_url.rstrip("/") + "/images/generations"


def image_gen_async_endpoint(base_url: str) -> str:
    return base_url.rstrip("/") + "/async/images/generations"


def image_gen_async_result_endpoint(base_url: str, task_id: str) -> str:
    from urllib.parse import quote

    return base_url.rstrip("/") + "/async-result/" + quote(str(task_id or "").strip(), safe="")
