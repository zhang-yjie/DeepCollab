"""tools/image_gen_tool.py — image_generate 工具（生图，主模型链路）。

调用独立生图 API（/images/generations，OpenAI images 兼容形态；当前智谱
GLM-Image），产出图片落盘 uploads/{conv_id}/ 并经 /api/uploads 服务前端展示。
端点路由由 backend/llm/image_gen.resolve_image_gen_target 决定：
当前角色（默认 main，含会话级角色覆盖）所属供应商配了生图模型就用它，
没配则抛 ImageGenUnavailable，明确提示该供应商未配置生图模型（不跨供应商兜底）。

护栏：prompt ≤1000 字符（GLM-Image 上限）、尺寸 512-2048 且为 32 的倍数、
每轮生成次数上限（guards.image_gen_max_per_turn，默认 4）、下载体积上限。
"""

import asyncio
import os
import re
import time
import uuid

import httpx

from backend.config import get_uploads_dir
from backend.core.context import get_generated_images, record_generated_image
from backend.llm.image_gen import (
    ImageGenUnavailable,
    image_gen_async_endpoint,
    image_gen_async_result_endpoint,
    image_gen_endpoint,
    resolve_image_gen_config,
)
from backend.tools.base import Tool, ToolResult


MAX_PROMPT_CHARS = 1000
MIN_SIDE_PX = 512
MAX_SIDE_PX = 2048
SIDE_PX_STEP = 32
DEFAULT_SIZE = "1280x1280"
DEFAULT_MAX_PER_TURN = 4
DOWNLOAD_MAX_BYTES = 20 * 1024 * 1024
API_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

_SIZE_RE = re.compile(r"^(\d{3,4})x(\d{3,4})$")
_EXT_BY_CONTENT_TYPE = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
_CONV_ID_RE = re.compile(r"^[0-9a-f-]+$")


def _validate_size(size: str) -> tuple[int, int] | None:
    m = _SIZE_RE.match(size)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if not (MIN_SIDE_PX <= w <= MAX_SIDE_PX and MIN_SIDE_PX <= h <= MAX_SIDE_PX):
        return None
    if w % SIDE_PX_STEP or h % SIDE_PX_STEP:
        return None
    return w, h


def _max_per_turn(config: dict | None) -> int:
    try:
        v = int(((config or {}).get("guards") or {}).get("image_gen_max_per_turn") or DEFAULT_MAX_PER_TURN)
    except (TypeError, ValueError):
        v = DEFAULT_MAX_PER_TURN
    return max(1, v)


async def _submit_async_task(client, base_url: str, payload: dict, headers: dict) -> dict:
    resp = await client.post(image_gen_async_endpoint(base_url), json=payload, headers=headers)
    if resp.status_code != 200:
        return {"error": f"异步生图提交返回 {resp.status_code}：{resp.text[:300]}"}
    body = resp.json()
    task_id = str(body.get("id") or "").strip()
    if not task_id:
        return {"error": f"异步生图未返回任务 id：{str(body)[:300]}"}
    return {"task_id": task_id}


async def _poll_async_task(client, base_url: str, task_id: str, interval_s: float, timeout_s: float) -> dict:
    url = image_gen_async_result_endpoint(base_url, task_id)
    deadline = time.monotonic() + timeout_s
    status = ""
    while True:
        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                return {"status": status, "error": f"异步生图查询返回 {resp.status_code}：{resp.text[:300]}"}
            body = resp.json()
        except Exception as e:
            return {"status": status, "error": f"异步生图查询失败: {e}"}
        status = str(body.get("task_status") or "").upper()
        if status == "SUCCESS":
            return {"status": status, "items": list(body.get("image_result") or [])}
        if status in ("FAIL", "FAILED", "FAILURE"):
            return {"status": status, "error": f"异步生图任务失败（{status}）：{str(body)[:300]}"}
        if time.monotonic() >= deadline:
            return {"status": status or "PROCESSING", "pending": True}
        if interval_s > 0:
            await asyncio.sleep(interval_s)


class ImageGenerateTool(Tool):
    name = "image_generate"
    description = (
        "生成图片（文生图）。输入英文或中文 prompt（≤1000 字符，描述主体/风格/构图/文字内容），"
        "可选 size（宽x高，如 1280x1280；长宽 512-2048px 且为 32 的倍数，"
        "推荐 1280x1280/1568x1056/1056x1568）。若上一轮返回异步任务仍在处理中，"
        "把返回的 task_id 作为参数再调用本工具即可取回结果（不会重新生成、不重复计费）。返回落盘后的图片相对路径，"
        "图片会随本轮回复展示给用户。适合海报/插画/示意图/配图等场景。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "图片描述（≤1000 字符；需要图中出现文字时在 prompt 中写明文字内容）",
            },
            "size": {
                "type": "string",
                "description": "尺寸 宽x高（默认 1280x1280；512-2048px 且为 32 的倍数）",
            },
            "task_id": {
                "type": "string",
                "description": "可选：上一轮异步生图返回的任务 id；传入时只查询该任务结果，不重新发起生成",
            },
        },
        "required": ["prompt"],
    }
    permissions = {"write"}
    idempotent = True

    async def execute(self, **kwargs) -> ToolResult:
        prompt = str(kwargs.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(success=False, message="prompt 不能为空")
        if len(prompt) > MAX_PROMPT_CHARS:
            return ToolResult(
                success=False,
                message=f"prompt 超长（{len(prompt)} > {MAX_PROMPT_CHARS} 字符），请精简后重试",
            )
        config = kwargs.get("__config__") or {}
        conv_id = str(kwargs.get("__conv_id__") or "").strip()
        if not conv_id or not _CONV_ID_RE.match(conv_id):
            return ToolResult(success=False, message="会话标识缺失或非法，无法落盘图片")

        try:
            target = resolve_image_gen_config(config)
        except ImageGenUnavailable as e:
            return ToolResult(success=False, message=str(e))
        base_url = target["base_url"]
        api_key = target["api_key"]
        model = target["model"]
        source = target["source"]
        mode = target["mode"]
        task_id = str(kwargs.get("task_id") or "").strip()

        size = str(kwargs.get("size") or "").strip().lower() or target["size"] or DEFAULT_SIZE
        dims = _validate_size(size)
        if dims is None:
            return ToolResult(
                success=False,
                message=(
                    f"size 非法：{size}。要求 宽x高，长宽均在 {MIN_SIDE_PX}-{MAX_SIDE_PX}px "
                    f"且为 {SIDE_PX_STEP} 的倍数（如 {DEFAULT_SIZE}）"
                ),
            )

        if not task_id:
            limit = _max_per_turn(config)
            done_count = len(get_generated_images())
            if done_count >= limit:
                return ToolResult(
                    success=False,
                    message=f"本轮已生成 {done_count} 张图片，达到上限 {limit}；如需更多请分轮进行",
                )

        payload = {"model": model, "prompt": prompt, "size": f"{dims[0]}x{dims[1]}"}
        if target["quality"]:
            payload["quality"] = target["quality"]
        if target["watermark"] is not None:
            payload["watermark_enabled"] = target["watermark"]
        headers = {"Authorization": f"Bearer {api_key}"}

        try:
            async with httpx.AsyncClient(timeout=API_TIMEOUT) as client:
                if task_id:
                    polled = await _poll_async_task(
                        client, base_url, task_id, target["poll_interval_s"], target["timeout_s"]
                    )
                elif mode == "async":
                    sub = await _submit_async_task(client, base_url, payload, headers)
                    if sub.get("error"):
                        return ToolResult(success=False, message=sub["error"])
                    task_id = sub["task_id"]
                    polled = await _poll_async_task(
                        client, base_url, task_id, target["poll_interval_s"], target["timeout_s"]
                    )
                else:
                    resp = await client.post(image_gen_endpoint(base_url), json=payload, headers=headers)
                    if resp.status_code != 200:
                        return ToolResult(
                            success=False,
                            message=f"生图 API 返回 {resp.status_code}：{resp.text[:300]}",
                        )
                    polled = {"status": "SUCCESS", "items": list(resp.json().get("data") or [])}
        except Exception as e:
            return ToolResult(success=False, message=f"生图 API 调用失败: {e}")

        if polled.get("error"):
            msg = polled["error"]
            if task_id:
                msg += f"（task_id={task_id}）"
            return ToolResult(success=False, message=msg, data={"task_id": task_id} if task_id else None)
        if polled.get("pending"):
            return ToolResult(
                success=False,
                message=(
                    f"异步生图任务仍在处理中（task_id={task_id}，已等待 {int(target['timeout_s'])}s，"
                    f"状态 {polled.get('status')}）；可稍后用该 task_id 作为参数再次调用 image_generate 查询结果"
                ),
                data={"task_id": task_id, "status": polled.get("status")},
            )

        items = polled.get("items") or []
        if not items:
            return ToolResult(success=False, message=f"生图 API 未返回图片数据：{str(polled)[:300]}")
        first = items[0] or {}
        url = str(first.get("url") or "").strip()
        b64 = str(first.get("b64_json") or "").strip()

        raw: bytes | None = None
        ext = "png"
        try:
            if url:
                if not url.lower().startswith(("http://", "https://")):
                    return ToolResult(success=False, message="生图 API 返回的图片地址非法")
                async with httpx.AsyncClient(timeout=API_TIMEOUT, follow_redirects=True) as client:
                    dl = await client.get(url)
                if dl.status_code != 200:
                    return ToolResult(success=False, message=f"图片下载失败（HTTP {dl.status_code}）")
                ctype = (dl.headers.get("content-type") or "").split(";")[0].strip().lower()
                if ctype and not ctype.startswith("image/"):
                    return ToolResult(success=False, message=f"下载内容不是图片（content-type={ctype}）")
                raw = dl.content
                ext = _EXT_BY_CONTENT_TYPE.get(ctype, "png")
            elif b64:
                import base64

                raw = base64.b64decode(b64)
            else:
                return ToolResult(success=False, message="生图 API 返回项缺少 url/b64_json")
        except Exception as e:
            return ToolResult(success=False, message=f"图片下载失败: {e}")

        if not raw:
            return ToolResult(success=False, message="图片内容为空")
        if len(raw) > DOWNLOAD_MAX_BYTES:
            return ToolResult(success=False, message=f"图片体积超限（{len(raw)} > {DOWNLOAD_MAX_BYTES} 字节）")

        d = os.path.join(get_uploads_dir(), conv_id)
        try:
            os.makedirs(d, exist_ok=True)
            name = f"{uuid.uuid4().hex}.{ext}"
            with open(os.path.join(d, name), "wb") as f:
                f.write(raw)
        except Exception as e:
            return ToolResult(success=False, message=f"图片落盘失败: {e}")

        rel = f"uploads/{conv_id}/{name}"
        record_generated_image(rel)
        return ToolResult(
            success=True,
            message=f"图片已生成并落盘：{rel}（{dims[0]}x{dims[1]}，来源 {source}，模型 {model}，{mode}）",
            data={"path": rel, "size": f"{dims[0]}x{dims[1]}", "source": source, "model": model, "mode": mode},
        )
