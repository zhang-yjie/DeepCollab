import logging
import re
from urllib.parse import quote

from backend.llm.providers import builtin_provider, find_provider

logger = logging.getLogger(__name__)

PROTOCOLS = ("zhipu", "ark", "kling")
DEFAULT_PROTOCOL = "zhipu"

_SIZE_RE = re.compile(r"^(\d+)x(\d+)$")
_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "9:21")
_KLING_RATIOS = ("21:9", "16:9", "9:16", "1:1", "4:3", "3:4")
_KLING_RATIOS_26 = ("16:9", "9:16", "1:1")

_HINTS = {
    "zhipu": "智谱填 https://open.bigmodel.cn/api/paas/v4、模型 cogvideox-3",
    "ark": "火山方舟填 https://ark.cn-beijing.volces.com/api/v3、模型 doubao-seedance-1-0-pro-250528",
    "kling": "可灵填 https://api-beijing.klingai.com、模型 kling-2.6",
}

_KLING_RES_PX = {"480p": 480, "720p": 720, "1080p": 1080}
_KLING_CAPS = (
    (("4.5",), ("480p", "1080p"), (3, 45, 1)),
    (("4.0-flash", "4-0-flash"), ("720p",), (3, 20, 1)),
    (("4.0", "4-0"), ("720p", "1080p"), (3, 30, 1)),
    (("3.0", "3-0", "v3"), ("720p", "1080p"), (3, 15, 1)),
    (("o1",), ("720p", "1080p"), (3, 10, 1)),
)
_KLING_DEFAULT_CAPS = (("720p", "1080p"), (5, 10, 5))


class VideoGenUnavailable(RuntimeError):
    pass


def _resolve_key(key: str) -> str:
    key = (key or "").strip()
    if key.startswith("${"):
        try:
            from backend.config.providers.credential_resolver import resolve

            return resolve(key) or ""
        except Exception:
            return ""
    return key


def _video_gen_cfg(cfg: dict) -> dict:
    vg = cfg.get("video_gen") if isinstance(cfg, dict) else None
    return vg if isinstance(vg, dict) else {}


def _protocol(value) -> str:
    p = str(value or "").strip().lower()
    return p if p in PROTOCOLS else DEFAULT_PROTOCOL


def _provider_video_gen_model(provider: dict | None) -> str:
    if not isinstance(provider, dict):
        return ""
    vg = provider.get("video_gen")
    if isinstance(vg, dict) and str(vg.get("model") or "").strip():
        return str(vg["model"]).strip()
    if isinstance(vg, str) and vg.strip():
        return vg.strip()
    for m in provider.get("models") or []:
        if isinstance(m, dict) and ((m.get("capabilities") or {}).get("video_gen")):
            name = str(m.get("name") or "").strip()
            if name:
                return name
    return ""


def _float_or(value, default: float, floor: float) -> float:
    try:
        return max(floor, float(value))
    except (TypeError, ValueError):
        return default


def _int_in(value, default: int, allowed: tuple) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return v if v in allowed else default


def resolve_video_gen_config(cfg: dict | None) -> dict:
    cfg = cfg or {}
    vg = _video_gen_cfg(cfg)
    protocol = _protocol(vg.get("protocol"))
    pid = str(vg.get("provider_id") or "").strip()
    provider = find_provider(cfg.get("providers") or [], pid) if pid else None
    if provider is None and pid:
        provider = builtin_provider(pid)
    provider = provider if isinstance(provider, dict) else {}
    base = str(vg.get("base_url") or "").strip() or str(provider.get("base_url") or "").strip()
    model = str(vg.get("model") or "").strip() or _provider_video_gen_model(provider)
    api_key = _resolve_key(str(vg.get("api_key") or "")) or _resolve_key(str(provider.get("api_key") or ""))
    if not base or not api_key or not model:
        raise VideoGenUnavailable(
            "未配置视频生成模型：请在设置「多模态 → 视频生成」中填写 API 地址、API Key 与模型名"
            f"（{_HINTS[protocol]}）后重试。"
        )
    a = vg.get("async") if isinstance(vg.get("async"), dict) else {}
    quality = str(vg.get("quality") or "").strip()
    return {
        "protocol": protocol,
        "base_url": base.rstrip("/"),
        "api_key": api_key,
        "model": model,
        "size": str(vg.get("size") or "").strip() or "1920x1080",
        "duration": _int_in(vg.get("duration"), 5, video_gen_durations(protocol, model)),
        "fps": _int_in(vg.get("fps"), 30, (30, 60)),
        "with_audio": vg.get("with_audio") is True,
        "quality": quality if quality in ("speed", "quality") else "",
        "poll_interval_s": _float_or(a.get("poll_interval_s"), 5.0, 0.0),
        "timeout_s": _float_or(a.get("timeout_s"), 600.0, 1.0),
    }


def video_gen_headers(target: dict) -> dict:
    return {"Authorization": f"Bearer {target.get('api_key') or ''}"}


def video_gen_submit_endpoint(target: dict, has_image: bool = False) -> str:
    proto = _protocol(target.get("protocol"))
    base = str(target.get("base_url") or "").rstrip("/")
    if proto == "ark":
        return base + "/contents/generations/tasks"
    if proto == "kling":
        model = quote(str(target.get("model") or "").strip(), safe="")
        return base + ("/image-to-video/" if has_image else "/text-to-video/") + model
    return base + "/videos/generations"


def video_gen_result_endpoint(target: dict, task_id: str) -> str:
    proto = _protocol(target.get("protocol"))
    base = str(target.get("base_url") or "").rstrip("/")
    if proto == "ark":
        return base + "/contents/generations/tasks/" + quote(str(task_id or "").strip(), safe="")
    if proto == "kling":
        return base + "/tasks?task_ids=" + quote(str(task_id or "").strip(), safe="")
    return base + "/async-result/" + quote(str(task_id or "").strip(), safe="")


def _ratio_of(size: str, allowed: tuple = _RATIOS) -> str:
    m = _SIZE_RE.match(str(size or "").strip().lower())
    if not m:
        return "16:9"
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return "16:9"
    ratio = w / h
    best, gap = "16:9", float("inf")
    for cand in allowed:
        a, b = cand.split(":")
        diff = abs(ratio - int(a) / int(b))
        if diff < gap:
            best, gap = cand, diff
    return best


def _ark_resolution(size: str) -> str:
    m = _SIZE_RE.match(str(size or "").strip().lower())
    if not m:
        return "720p"
    short = min(int(m.group(1)), int(m.group(2)))
    if short >= 1080:
        return "1080p"
    return "480p" if short < 720 else "720p"


def _kling_ratios(model: str) -> tuple:
    m = str(model or "").strip().lower()
    return _KLING_RATIOS_26 if ("2.6" in m or "2-6" in m) else _KLING_RATIOS


def _kling_caps(model: str) -> tuple:
    m = str(model or "").strip().lower()
    for keys, resolutions, duration in _KLING_CAPS:
        if any(k in m for k in keys):
            return resolutions, duration
    return _KLING_DEFAULT_CAPS


def video_gen_durations(protocol: str, model: str) -> tuple:
    if _protocol(protocol) == "kling":
        lo, hi, step = _kling_caps(model)[1]
        return tuple(range(lo, hi + 1, step))
    return (5, 10)


def video_gen_durations_text(protocol: str, model: str) -> str:
    allowed = video_gen_durations(protocol, model)
    if allowed == tuple(range(allowed[0], allowed[-1] + 1)):
        return f"{allowed[0]}~{allowed[-1]} 秒"
    return " / ".join(str(d) for d in allowed) + " 秒"


def _kling_resolution(size: str, model: str) -> str:
    allowed = _kling_caps(model)[0]
    m = _SIZE_RE.match(str(size or "").strip().lower())
    if not m:
        return "1080p" if "1080p" in allowed else allowed[-1]
    short = min(int(m.group(1)), int(m.group(2)))
    fits = [r for r in allowed if _KLING_RES_PX[r] <= short]
    return fits[-1] if fits else allowed[0]


def _kling_settings(target: dict, with_ratio: bool) -> dict:
    settings = {
        "resolution": _kling_resolution(target["size"], target["model"]),
        "duration": int(target["duration"]),
    }
    if with_ratio:
        settings["aspect_ratio"] = _ratio_of(target["size"], _kling_ratios(target["model"]))
    if target.get("with_audio"):
        settings["audio"] = "native"
    return settings


def _zhipu_payload(target: dict, prompt: str, refs: list[str]) -> dict:
    payload = {
        "model": target["model"],
        "prompt": prompt,
        "size": target["size"],
        "fps": target["fps"],
        "duration": target["duration"],
        "with_audio": target["with_audio"],
    }
    if target.get("quality"):
        payload["quality"] = target["quality"]
    if len(refs) == 1:
        payload["image_url"] = refs[0]
    elif len(refs) > 1:
        payload["image_url"] = refs[:2]
        payload["quality"] = "speed"
    return payload


def _ark_payload(target: dict, prompt: str, refs: list[str]) -> dict:
    content: list[dict] = [{"type": "text", "text": prompt}]
    pair = len(refs) > 1
    for idx, ref in enumerate(refs[:2]):
        item = {"type": "image_url", "image_url": {"url": ref}}
        if pair:
            item["role"] = "first_frame" if idx == 0 else "last_frame"
        content.append(item)
    payload = {
        "model": target["model"],
        "content": content,
        "resolution": _ark_resolution(target["size"]),
        "ratio": _ratio_of(target["size"]),
        "duration": target["duration"],
        "watermark": False,
    }
    if target.get("with_audio"):
        payload["generate_audio"] = True
    return payload


def _kling_payload(target: dict, prompt: str, refs: list[str]) -> dict:
    if not refs:
        return {"prompt": prompt, "settings": _kling_settings(target, True)}
    contents = [
        {"type": "prompt", "text": prompt},
        {"type": "first_frame", "url": refs[0]},
    ]
    if len(refs) > 1:
        contents.append({"type": "last_frame", "url": refs[1]})
    return {"contents": contents, "settings": _kling_settings(target, False)}


def video_gen_payload(target: dict, prompt: str, images: list | None = None) -> dict:
    refs = [str(x).strip() for x in (images or []) if str(x or "").strip()]
    proto = _protocol(target.get("protocol"))
    if proto == "ark":
        return _ark_payload(target, prompt, refs)
    if proto == "kling":
        return _kling_payload(target, prompt, refs)
    return _zhipu_payload(target, prompt, refs)


def _kling_video_url(data: dict) -> str:
    result = data.get("task_result") if isinstance(data.get("task_result"), dict) else {}
    for v in result.get("videos") or []:
        cand = str((v or {}).get("url") or "").strip() if isinstance(v, dict) else str(v or "").strip()
        if cand:
            return cand
    for o in data.get("outputs") or []:
        if not isinstance(o, dict):
            continue
        if str(o.get("type") or "video").strip() not in ("", "video"):
            continue
        cand = str(o.get("url") or "").strip()
        if cand:
            return cand
    return ""


def parse_video_gen_submit(protocol: str, body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    proto = _protocol(protocol)
    if proto == "kling":
        code = body.get("code")
        if code not in (None, 0, "0"):
            return {"error": f"视频生成提交失败（code={code}）：{str(body.get('message') or '')[:200]}"}
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        task_id = str(data.get("id") or data.get("task_id") or "").strip()
    else:
        task_id = str(body.get("id") or "").strip()
    if not task_id:
        return {"error": f"视频生成未返回任务 id：{str(body)[:300]}"}
    return {"task_id": task_id}


def parse_video_gen_response(protocol: str, body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    proto = _protocol(protocol)
    if proto == "ark":
        status = str(body.get("status") or "").strip().lower()
        if status == "succeeded":
            content = body.get("content") if isinstance(body.get("content"), dict) else {}
            return {"state": "success", "status": status, "url": str(content.get("video_url") or "").strip()}
        if status in ("failed", "expired", "cancelled"):
            err = body.get("error") if isinstance(body.get("error"), dict) else {}
            msg = str(err.get("message") or err.get("code") or "").strip()
            detail = f"：{msg}" if msg else ""
            return {"state": "failed", "status": status, "error": f"视频生成任务失败（{status}）{detail}"[:300]}
        return {"state": "pending", "status": status}
    if proto == "kling":
        code = body.get("code")
        if code not in (None, 0, "0"):
            msg = str(body.get("message") or "").strip()
            detail = f"：{msg}" if msg else ""
            return {"state": "failed", "status": "", "error": f"视频生成任务失败（code={code}）{detail}"[:300]}
        data = body.get("data")
        if isinstance(data, list):
            item = data[0] if data and isinstance(data[0], dict) else {}
        elif isinstance(data, dict):
            item = data
        else:
            item = {}
        status = str(item.get("status") or item.get("task_status") or "").strip().lower()
        if status in ("succeed", "succeeded", "success"):
            return {"state": "success", "status": status, "url": _kling_video_url(item)}
        if status in ("failed", "fail"):
            msg = str(item.get("message") or item.get("task_status_msg") or body.get("message") or "").strip()
            detail = f"：{msg}" if msg else ""
            return {"state": "failed", "status": status, "error": f"视频生成任务失败（{status}）{detail}"[:300]}
        return {"state": "pending", "status": status}
    status = str(body.get("task_status") or "").strip().upper()
    if status == "SUCCESS":
        url = ""
        for it in body.get("video_result") or []:
            cand = str((it or {}).get("url") or "").strip() if isinstance(it, dict) else str(it or "").strip()
            if cand:
                url = cand
                break
        return {"state": "success", "status": status, "url": url}
    if status in ("FAIL", "FAILED", "FAILURE"):
        return {"state": "failed", "status": status, "error": f"视频生成任务失败（{status}）：{str(body)[:300]}"}
    return {"state": "pending", "status": status}
