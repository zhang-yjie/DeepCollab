import asyncio
import base64
import os
import re
import time
import uuid

import httpx

from backend.config import get_uploads_dir
from backend.core.context import get_generated_videos, record_generated_video
from backend.llm.video_gen import (
    VideoGenUnavailable,
    parse_video_gen_response,
    parse_video_gen_submit,
    resolve_video_gen_config,
    video_gen_durations,
    video_gen_durations_text,
    video_gen_headers,
    video_gen_payload,
    video_gen_result_endpoint,
    video_gen_submit_endpoint,
)
from backend.tools.base import Tool, ToolResult


MAX_PROMPT_CHARS = 512
DEFAULT_MAX_PER_TURN = 2
DOWNLOAD_MAX_BYTES = 200 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
API_TIMEOUT = httpx.Timeout(180.0, connect=10.0)

_SIZE_RE = re.compile(r"^(\d{3,4})x(\d{3,4})$")
_CONV_ID_RE = re.compile(r"^[0-9a-f-]+$")

_IMAGE_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
_VIDEO_EXT_BY_CONTENT_TYPE = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
}
_VIDEO_EXT_BY_URL = ((".mp4", "mp4"), (".mov", "mov"), (".webm", "webm"))
WORKSPACE_VIDEO_SUBDIR = os.path.join("output", "videos")


def _validate_size(size: str) -> str:
    m = _SIZE_RE.match(size)
    if not m:
        return ""
    w, h = int(m.group(1)), int(m.group(2))
    if not (256 <= w <= 4096 and 256 <= h <= 4096):
        return ""
    return f"{w}x{h}"


def _max_per_turn(config: dict | None) -> int:
    try:
        v = int(((config or {}).get("guards") or {}).get("video_gen_max_per_turn") or DEFAULT_MAX_PER_TURN)
    except (TypeError, ValueError):
        v = DEFAULT_MAX_PER_TURN
    return max(1, v)


def _image_ref(value: str, allow_webp: bool = True) -> tuple[str, str]:
    s = str(value or "").strip()
    if not s:
        return "", ""
    low = s.lower()
    if low.startswith("data:"):
        if not allow_webp and not any(m in low.partition(",")[0] for m in ("image/png", "image/jpeg", "image/jpg")):
            return "", "当前可灵协议参考图只支持 jpg/png，请先转换格式后重试"
        return s, ""
    if low.startswith(("http://", "https://")):
        return s, ""
    root = os.path.abspath(get_uploads_dir())
    rel = s[len("uploads/") :] if s.startswith("uploads/") else s
    path = os.path.abspath(os.path.join(root, rel))
    if not (path == root or path.startswith(root + os.sep)):
        return "", f"参考图路径越界：{s}（只允许 uploads 目录内文件或 http(s) 地址）"
    if not os.path.isfile(path):
        return "", f"参考图不存在：{s}"
    if os.path.getsize(path) > MAX_IMAGE_BYTES:
        return "", f"参考图超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB，请换一张"
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    mime = _IMAGE_MIME.get(ext)
    if not mime:
        return "", f"参考图格式不支持：.{ext}（支持 png/jpg/jpeg/webp）"
    if ext == "webp" and not allow_webp:
        return "", "当前可灵协议参考图只支持 jpg/png，请先转换格式后重试"
    with open(path, "rb") as f:
        raw = f.read()
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}", ""


async def _submit(client, target: dict, payload: dict, headers: dict, has_image: bool) -> dict:
    resp = await client.post(video_gen_submit_endpoint(target, has_image), json=payload, headers=headers)
    if resp.status_code != 200:
        return {"error": f"视频生成提交返回 {resp.status_code}：{resp.text[:300]}"}
    try:
        body = resp.json()
    except Exception:
        return {"error": f"视频生成提交返回非 JSON：{resp.text[:300]}"}
    return parse_video_gen_submit(target["protocol"], body)


async def _poll(client, target: dict, task_id: str, headers: dict, interval_s: float, timeout_s: float) -> dict:
    url = video_gen_result_endpoint(target, task_id)
    deadline = time.monotonic() + timeout_s
    status = ""
    while True:
        try:
            resp = await client.get(url, headers=headers)
        except Exception as e:
            return {"status": status, "error": f"视频生成查询失败: {e}"}
        if resp.status_code != 200:
            return {"status": status, "error": f"视频生成查询返回 {resp.status_code}：{resp.text[:300]}"}
        try:
            body = resp.json()
        except Exception:
            return {"status": status, "error": f"视频生成查询返回非 JSON：{resp.text[:300]}"}
        parsed = parse_video_gen_response(target["protocol"], body)
        status = str(parsed.get("status") or status)
        if parsed.get("state") == "success":
            return {"status": status, "url": str(parsed.get("url") or "").strip()}
        if parsed.get("state") == "failed":
            return {"status": status, "error": str(parsed.get("error") or "视频生成任务失败")}
        if time.monotonic() >= deadline:
            return {"status": status or "processing", "pending": True}
        if interval_s > 0:
            await asyncio.sleep(interval_s)


def _ext_from(url: str, content_type: str) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _VIDEO_EXT_BY_CONTENT_TYPE:
        return _VIDEO_EXT_BY_CONTENT_TYPE[ct]
    low = url.lower().split("?")[0]
    for suffix, ext in _VIDEO_EXT_BY_URL:
        if low.endswith(suffix):
            return ext
    return "mp4"


def _save_video_to_workspace(workspace: str, name: str, raw: bytes, conv_id: str) -> str:
    ws = str(workspace or "").strip()
    if not ws or not os.path.isdir(ws):
        return ""
    d = os.path.join(ws, WORKSPACE_VIDEO_SUBDIR)
    path = os.path.join(d, name)
    try:
        os.makedirs(d, exist_ok=True)
        with open(path, "wb") as f:
            f.write(raw)
    except Exception:
        return ""
    try:
        from backend.core import temp_manifest

        temp_manifest.record(
            path, conv_id=conv_id, kind=temp_manifest.KIND_DELIVERABLE,
            tool="video_generate", workspace=ws,
        )
    except Exception:
        pass
    return path


class VideoGenerateTool(Tool):
    name = "video_generate"
    description = (
        "生成视频（文生视频 / 图生视频 / 首尾帧）。输入 prompt（≤512 字符，描述画面、镜头与动作），"
        "可选 image（首帧参考图：uploads/ 相对路径或 http(s) 地址）与 last_frame（尾帧图，须与 image 同时给）"
        "做图生视频或首尾帧过渡；可选 size（如 1920x1080）、duration（秒，缺省用设置值，范围随模型）。"
        "按设置里的接口协议分派到智谱 / 火山方舟 Seedance / 可灵，无需自行指定厂商。"
        "该接口为异步任务，通常需要 1-5 分钟；若返回仍在处理中的 task_id，"
        "把 task_id 作为参数再次调用本工具即可取回结果（不会重新生成、不重复计费）。"
        "返回落盘后的视频相对路径，视频会随本轮回复展示给用户。"
        "会话设置了工作区时，视频另存一份到工作区的 output/videos/ 目录。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "视频描述（≤512 字符）"},
            "image": {"type": "string", "description": "可选：首帧参考图（uploads/ 相对路径或 http(s) 地址，≤5MB）"},
            "last_frame": {"type": "string", "description": "可选：尾帧参考图，用于首尾帧过渡，须同时提供 image"},
            "size": {"type": "string", "description": "分辨率，如 1920x1080 / 1080x1920"},
            "duration": {"type": "integer", "description": "时长（秒），缺省用设置值；范围随模型（可灵 2.6 仅 5/10，4.5-preview 3~45）"},
            "task_id": {"type": "string", "description": "可选：上一轮异步视频任务 id，传入时只查询结果、不重新生成"},
        },
        "required": ["prompt"],
    }
    permissions = {"write"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        prompt = str(kwargs.get("prompt") or "").strip()
        task_id = str(kwargs.get("task_id") or "").strip()
        if not prompt and not task_id:
            return ToolResult(success=False, message="prompt 不能为空")
        if len(prompt) > MAX_PROMPT_CHARS:
            return ToolResult(success=False, message=f"prompt 超长（{len(prompt)} > {MAX_PROMPT_CHARS} 字符），请精简后重试")
        config = kwargs.get("__config__") or {}
        conv_id = str(kwargs.get("__conv_id__") or "").strip()
        if not conv_id or not _CONV_ID_RE.match(conv_id):
            return ToolResult(success=False, message="会话标识缺失或非法，无法落盘视频")
        try:
            target = resolve_video_gen_config(config)
        except VideoGenUnavailable as e:
            return ToolResult(success=False, message=str(e))

        size = str(kwargs.get("size") or "").strip().lower() or target["size"]
        dims = _validate_size(size)
        if not dims:
            return ToolResult(success=False, message=f"size 非法：{size}。要求 宽x高，如 1920x1080")
        duration = kwargs.get("duration")
        if isinstance(duration, str) and duration.strip().isdigit():
            duration = int(duration.strip())
        if duration in (None, ""):
            duration = None
        if duration is not None and duration not in video_gen_durations(target["protocol"], target["model"]):
            return ToolResult(
                success=False,
                message=(
                    "duration 超出模型范围：仅支持 "
                    f"{video_gen_durations_text(target['protocol'], target['model'])}"
                ),
            )
        payload_target = dict(target)
        payload_target["size"] = dims
        if duration is not None:
            payload_target["duration"] = int(duration)

        refs: list[str] = []
        image_raw = str(kwargs.get("image") or "").strip()
        last_raw = str(kwargs.get("last_frame") or "").strip()
        if last_raw and not image_raw:
            return ToolResult(success=False, message="首尾帧模式需要同时提供 image 与 last_frame")
        if not task_id:
            limit = _max_per_turn(config)
            done = len(get_generated_videos())
            if done >= limit:
                return ToolResult(success=False, message=f"本轮已生成 {done} 个视频，达到上限 {limit}；如需更多请分轮进行")
            for raw in (image_raw, last_raw):
                if not raw:
                    continue
                ref, err = _image_ref(raw, allow_webp=target["protocol"] != "kling")
                if err:
                    return ToolResult(success=False, message=err)
                refs.append(ref)

        headers = video_gen_headers(target)
        try:
            async with httpx.AsyncClient(timeout=API_TIMEOUT) as client:
                if task_id:
                    polled = await _poll(
                        client, target, task_id, headers,
                        target["poll_interval_s"], target["timeout_s"],
                    )
                else:
                    payload = video_gen_payload(payload_target, prompt, refs)
                    sub = await _submit(client, payload_target, payload, headers, bool(refs))
                    if sub.get("error"):
                        return ToolResult(success=False, message=sub["error"])
                    task_id = sub["task_id"]
                    polled = await _poll(
                        client, payload_target, task_id, headers,
                        target["poll_interval_s"], target["timeout_s"],
                    )
        except Exception as e:
            return ToolResult(success=False, message=f"视频生成 API 调用失败: {e}")

        if polled.get("error"):
            msg = polled["error"]
            if task_id:
                msg += f"（task_id={task_id}）"
            return ToolResult(success=False, message=msg, data={"task_id": task_id} if task_id else None)
        if polled.get("pending"):
            return ToolResult(
                success=False,
                message=(
                    f"视频仍在生成中（task_id={task_id}，已等待 {int(target['timeout_s'])}s，状态 {polled.get('status')}）；"
                    "可稍后用该 task_id 作为参数再次调用 video_generate 查询结果"
                ),
                data={"task_id": task_id, "status": polled.get("status")},
            )

        url = str(polled.get("url") or "").strip()
        if not url:
            return ToolResult(success=False, message=f"视频生成未返回视频地址：{str(polled)[:300]}")
        if not url.lower().startswith(("http://", "https://")):
            return ToolResult(success=False, message="视频生成返回的地址非法")

        try:
            async with httpx.AsyncClient(timeout=API_TIMEOUT, follow_redirects=True) as client:
                dl = await client.get(url)
        except Exception as e:
            return ToolResult(success=False, message=f"视频下载失败: {e}")
        if dl.status_code != 200:
            return ToolResult(success=False, message=f"视频下载失败（HTTP {dl.status_code}）")
        ctype = (dl.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype and not (ctype.startswith("video/") or ctype == "application/octet-stream"):
            return ToolResult(success=False, message=f"下载内容不是视频（content-type={ctype}）")
        raw = dl.content
        if not raw:
            return ToolResult(success=False, message="视频内容为空")
        if len(raw) > DOWNLOAD_MAX_BYTES:
            return ToolResult(success=False, message=f"视频体积超限（{len(raw)} > {DOWNLOAD_MAX_BYTES} 字节）")

        ext = _ext_from(url, ctype)
        d = os.path.join(get_uploads_dir(), conv_id)
        try:
            os.makedirs(d, exist_ok=True)
            name = f"{uuid.uuid4().hex}.{ext}"
            with open(os.path.join(d, name), "wb") as f:
                f.write(raw)
        except Exception as e:
            return ToolResult(success=False, message=f"视频落盘失败: {e}")

        rel = f"uploads/{conv_id}/{name}"
        record_generated_video(rel)
        ws_path = _save_video_to_workspace(kwargs.get("__workspace__") or "", name, raw, conv_id)
        meta = f"{dims}，{payload_target['duration']}s"
        if target["protocol"] == "zhipu":
            meta += f"，{target['fps']}fps"
        ws_note = f"；已另存到工作区 {os.path.join(WORKSPACE_VIDEO_SUBDIR, name)}" if ws_path else ""
        return ToolResult(
            success=True,
            message=f"视频已生成并落盘：{rel}（{meta}，模型 {target['model']}）{ws_note}",
            data={
                "path": rel,
                "workspace_path": ws_path,
                "size": dims,
                "duration": payload_target["duration"],
                "fps": target["fps"],
                "model": target["model"],
                "task_id": task_id,
            },
        )
