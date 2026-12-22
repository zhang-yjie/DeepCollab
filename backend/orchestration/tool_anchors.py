import json
import os
import time

ANCHOR_DIR_NAME = "tool_anchors"
MAX_ANCHORS = 200
MAX_RESULT_CHARS = 100_000
ARGS_PREVIEW_CHARS = 120


def anchor_file_path(data_dir: str, conv_id: str) -> str:
    return os.path.join(data_dir, ANCHOR_DIR_NAME, f"{conv_id}.json")


def load_turn_anchors(data_dir: str, conv_id: str) -> dict | None:
    if not data_dir or not conv_id:
        return None
    path = anchor_file_path(data_dir, conv_id)
    try:
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("msg_id") is None or not isinstance(payload.get("anchors"), list):
        return None
    return payload


def store_turn_anchors(data_dir: str, conv_id: str, msg_id, anchors: list | None) -> bool:
    if not data_dir or not conv_id:
        return False
    path = anchor_file_path(data_dir, conv_id)
    try:
        entries = []
        for i, item in enumerate((anchors or [])[:MAX_ANCHORS]):
            if not isinstance(item, dict):
                continue
            result_text = str(item.get("result") or "")
            entries.append({
                "anchor": str(item.get("anchor") or f"T{i + 1}"),
                "name": str(item.get("name") or ""),
                "args": item.get("args") if isinstance(item.get("args"), dict) else {},
                "success": bool(item.get("success")),
                "result": result_text,
                "size": len(result_text),
            })
        if not entries or msg_id is None:
            if os.path.exists(path):
                os.remove(path)
            return False
        payload = {
            "conv_id": conv_id,
            "msg_id": msg_id,
            "created_at": time.time(),
            "anchors": entries,
        }
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def args_preview(args) -> str:
    try:
        text = json.dumps(args or {}, ensure_ascii=False, sort_keys=True)
    except Exception:
        text = str(args)
    if len(text) > ARGS_PREVIEW_CHARS:
        text = text[:ARGS_PREVIEW_CHARS] + "…"
    return text


def format_anchor_block(payload: dict) -> str:
    anchors = payload.get("anchors") or []
    if not anchors:
        return ""
    lines = [
        "---",
        "【上一轮工具调用锚点】上一条回复的结论来自以下工具调用；上下文里的结果可能已截断，"
        "需要完整结果时调用 get_tool_result(anchor=锚点编号)：",
    ]
    for item in anchors:
        status = "成功" if item.get("success") else "失败"
        lines.append(
            f"[{item.get('anchor')}] {item.get('name')}({args_preview(item.get('args'))}) "
            f"→ {status}，结果 {item.get('size', 0)} 字符"
        )
    return "\n".join(lines)
