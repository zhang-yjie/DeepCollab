import logging
import time

logger = logging.getLogger(__name__)

DRAFT_FLUSH_BYTES = 2048
DRAFT_FLUSH_INTERVAL_S = 2.0

_DRAFTS: dict[str, dict] = {}
_MEMORY = None
_TURN_CLIENT: dict[str, str] = {}


def bind_memory(memory) -> None:
    global _MEMORY
    _MEMORY = memory


def bind_turn_client_id(conv_id: str, client_msg_id: str) -> None:
    cid = str(client_msg_id or "").strip()
    if cid:
        _TURN_CLIENT[conv_id] = cid
    else:
        _TURN_CLIENT.pop(conv_id, None)


def turn_client_id(conv_id: str) -> str:
    return _TURN_CLIENT.get(conv_id, "")


def unbind_turn_client_id(conv_id: str) -> None:
    _TURN_CLIENT.pop(conv_id, None)


def register(conv_id: str, getter, speaker: str = "") -> None:
    _DRAFTS[conv_id] = {
        "conv_id": conv_id,
        "getter": getter,
        "speaker": speaker or "",
        "client_msg_id": _TURN_CLIENT.get(conv_id, ""),
        "msg_id": None,
        "dirty": False,
        "pending_bytes": 0,
        "last_flush": time.monotonic(),
    }


def unregister(conv_id: str) -> None:
    _DRAFTS.pop(conv_id, None)


def get_entry(conv_id: str) -> dict | None:
    return _DRAFTS.get(conv_id)


def is_pending(conv_id: str) -> bool:
    e = _DRAFTS.get(conv_id)
    return bool(e and e.get("dirty"))


def mark_dirty(conv_id: str, delta: int = 0) -> None:
    e = _DRAFTS.get(conv_id)
    if e is None:
        return
    e["dirty"] = True
    e["pending_bytes"] = int(e.get("pending_bytes") or 0) + max(0, int(delta or 0))
    now = time.monotonic()
    if e["pending_bytes"] < DRAFT_FLUSH_BYTES and now - e["last_flush"] < DRAFT_FLUSH_INTERVAL_S:
        return
    _flush_entry(e, now)


def flush_conv(conv_id: str) -> bool:
    e = _DRAFTS.get(conv_id)
    if e is None:
        return False
    return _flush_entry(e, time.monotonic())


def flush_all() -> int:
    n = 0
    for conv_id in list(_DRAFTS.keys()):
        if flush_conv(conv_id):
            n += 1
    return n


def _flush_entry(e: dict, now: float) -> bool:
    memory = _MEMORY
    if memory is None:
        return False
    try:
        text, reasoning = e["getter"]()
    except Exception:
        return False
    text = text or ""
    reasoning = reasoning or ""
    if not text.strip() and not reasoning.strip():
        e["pending_bytes"] = 0
        e["last_flush"] = now
        e["dirty"] = False
        return False
    try:
        mid = memory.upsert_draft_message(
            e["conv_id"], text, reasoning_content=reasoning, speaker=e.get("speaker") or "",
            client_msg_id=e.get("client_msg_id") or "",
        )
    except Exception as ex:
        logger.warning("draft_registry: conv=%s 草稿落盘失败: %s", e["conv_id"], ex)
        return False
    if not mid:
        return False
    e["msg_id"] = mid
    e["pending_bytes"] = 0
    e["last_flush"] = now
    e["dirty"] = False
    return True
