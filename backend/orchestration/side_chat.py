import asyncio
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

SIDE_CHAT_PERSONA = "side-chat"
SIDE_CHAT_CORE_NAMES = ("security-core", "language-core")
SNAPSHOT_MAX_CHARS = 60000
HISTORY_MAX_MESSAGES = 40
HISTORY_MAX_CHARS = 12000
SIDE_CHAT_FALLBACK_MAX_TOKENS = 8192
SIDE_CHAT_FLUSH_CHARS = 256
SIDE_CHAT_FLUSH_INTERVAL = 0.08
SNAPSHOT_ACK = "已读取主对话内容，请提问。"

SIDE_CHAT_TOOL_NAMES = (
    "file_read", "read_large_file", "file_list", "file_tree", "grep", "glob",
    "outline", "symbol_detail", "read_lines", "project_index",
    "search_history", "search_knowledge_base",
    "web_fetch", "web_search",
)
SIDE_CHAT_TOOL_ROUNDS = 250
SIDE_CHAT_LEAK_RETRY = 2
SIDE_CHAT_LEAK_NOTE = (
    "（本轮模型以文本形式输出了工具调用，相关片段已隐藏且未执行；"
    "请重发问题或补充说明后重试。）"
)
SIDE_CHAT_EMPTY_RETRY = 2
SIDE_CHAT_EMPTY_RETRY_PROMPT = (
    "【系统提示】检测到本轮仅输出思考（reasoning）而未产出正文。"
    "请直接输出最终答案正文，不要再停留在思考阶段。"
)
SIDE_CHAT_TRUNCATED_RETRY_PROMPT = (
    "【系统提示】上一轮在思考阶段被输出长度上限截断，未产出正文。"
    "请压缩思维链篇幅，直接输出结论正文。"
)
SIDE_CHAT_EMPTY_NOTE = (
    "（模型本轮未产出正文（仅思考或无输出），"
    f"已自动重试 {SIDE_CHAT_EMPTY_RETRY} 次仍未恢复。请重发问题或换个问法后重试。）"
)
SIDE_CHAT_TRUNCATED_NOTE = (
    "（本轮输出在思考阶段被长度上限截断，未产出正文，"
    f"已自动重试 {SIDE_CHAT_EMPTY_RETRY} 次仍未恢复。请缩短问题或换个问法后重试。）"
)
SIDE_CHAT_WEB_SEARCH = "web_search"
SIDE_CHAT_TOOLS_OFF_NOTE = (
    "### 本轮未开启工具\n\n"
    "用户在咨询窗口关闭了「工具」开关，本轮没有提供任何工具：不要调用工具，"
    "也不要声称读过文件、查过代码或联网核实过。需要这些依据时，说明用户可先打开咨询窗口上方的「工具」开关，"
    "再基于主对话内容与自身知识作答。"
)
SIDE_CHAT_FINAL_NOTE = (
    "### 工具轮次已用尽\n\n"
    "本次咨询的工具调用轮次已达上限，本轮不再提供任何工具。不要调用工具，"
    "也不要声称还要继续读取文件或联网核实；请基于已获得的工具结果和主对话内容直接给出结论。"
    "信息确实不足时，说明缺什么、建议用户如何补充。"
)
SIDE_CHAT_COMPACT_RATIO = 0.8
SIDE_CHAT_COMPACT_TARGET_TOKENS = 2000
SIDE_CHAT_COMPACT_DEFAULT_INPUT = 600000
SIDE_CHAT_COMPACT_INPUT_CAP = 200000
SIDE_CHAT_COMPACT_NOTE = (
    "### 较早咨询记录已压缩\n\n"
    "本次咨询较早的工具结果与问答因占用过长已压缩为下面的摘要，主对话上下文未受影响；"
    "摘要信息不足时，可以重新读取需要的文件或重新提问。\n\n"
)
SIDE_CHAT_COMPACT_DEGRADE = (
    "（较早内容因过长已丢弃，只保留最近提问；需要细节请重新读取需要的文件）"
)


def _fragment_text(registry, name: str) -> str:
    try:
        fragment = registry.get(name) if registry else None
    except Exception:
        fragment = None
    return str(getattr(fragment, "content", "") or "").strip()


def build_system_prompt() -> str:
    from backend.core.prompt_registry import get_registry, substitute_role_names

    registry = get_registry()
    parts = []
    for name in SIDE_CHAT_CORE_NAMES:
        text = _fragment_text(registry, name)
        if text:
            parts.append(text)
    persona = _fragment_text(registry, SIDE_CHAT_PERSONA)
    if persona:
        parts.append(persona)
    return substitute_role_names("\n\n".join(parts))


def _speaker_label(message: dict) -> str:
    if str(message.get("role") or "") == "user":
        return "用户"
    return str(message.get("speaker") or "").strip() or "assistant"


def _stored_lines(memory, conv_id: str) -> tuple[list[str], int]:
    try:
        messages = memory.get_messages(conv_id) or []
    except Exception as exc:
        logger.warning("side_chat: conv=%s 读取主对话消息失败: %r", conv_id, exc)
        messages = []
    lines = []
    anchor_id = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        try:
            msg_id = int(message.get("id") or 0)
        except Exception:
            msg_id = 0
        anchor_id = max(anchor_id, msg_id)
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        lines.append(f"[#{msg_id} {_speaker_label(message)}] {content}")
    return lines, anchor_id


def _draft_block(conv_id: str) -> str:
    try:
        from backend.orchestration import draft_registry

        entry = draft_registry.get_entry(conv_id)
    except Exception:
        entry = None
    if not entry:
        return ""
    try:
        text, reasoning = entry["getter"]()
    except Exception:
        return ""
    text = str(text or "").strip()
    reasoning = str(reasoning or "").strip()
    if not text and not reasoning:
        return ""
    speaker = str(entry.get("speaker") or "").strip() or "assistant"
    blocks = []
    if reasoning:
        blocks.append(f"[{speaker} 思考中] {reasoning}")
    if text:
        blocks.append(f"[{speaker} 正文生成中] {text}")
    return "\n".join(blocks)


def build_snapshot(memory, conv_id: str) -> tuple[str, int]:
    lines, anchor_id = _stored_lines(memory, conv_id)
    joined = "\n".join(lines)
    clipped = False
    if len(joined) > SNAPSHOT_MAX_CHARS:
        joined = joined[-SNAPSHOT_MAX_CHARS:]
        clipped = True
    head = "以下是主对话内容"
    if anchor_id:
        head += f"（截至消息 #{anchor_id}）"
    if clipped:
        head += "，更早的内容因过长已截断"
    head += "：\n\n"
    blocks = [head + joined if joined else head + "（暂无已落库消息）"]
    draft = _draft_block(conv_id)
    if draft:
        blocks.append("以下是主对话此刻正在生成、尚未落库的内容（可能不完整）：\n\n" + draft)
    return "\n\n".join(blocks), anchor_id


def _normalize_history(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    items = []
    for entry in raw[-HISTORY_MAX_MESSAGES:]:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or "").strip()
        if role not in ("user", "assistant"):
            continue
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        items.append({"role": role, "content": content})
    while items and items[0]["role"] != "user":
        items.pop(0)
    kept = []
    total = 0
    for item in reversed(items):
        total += len(item["content"])
        if kept and total > HISTORY_MAX_CHARS:
            break
        kept.append(item)
    kept.reverse()
    return kept


def build_messages(history: list[dict], system_prompt: str, snapshot: str) -> list[dict]:
    messages = [{"role": "system", "content": system_prompt}]
    if snapshot:
        messages.append({"role": "user", "content": snapshot})
        messages.append({"role": "assistant", "content": SNAPSHOT_ACK})
    messages.extend(history)
    return messages


def resolve_target_role(store, conv_id: str) -> str:
    state = None
    if store is not None:
        try:
            state = store.load(conv_id)
        except Exception:
            state = None
    role = str(getattr(state, "active_role", "") or "").strip()
    return role or "main"


def resolve_creds(memory, conv_id: str, config, llm_manager, role: str) -> tuple:
    from backend.core.context import (
        config_var,
        llm_manager_var,
        load_role_overrides,
        memory_var,
        resolve_role_credentials_live,
        role_overrides_cache_var,
    )

    if config:
        config_var.set(config)
    if memory is not None:
        memory_var.set(memory)
    if llm_manager is not None:
        llm_manager_var.set(llm_manager)
    role_overrides_cache_var.set(None)
    load_role_overrides(memory, conv_id)
    _cfg, model, api_key, base_url, api_format, provider_id = resolve_role_credentials_live(
        config, role=role
    )
    return (model, api_key, base_url, api_format, provider_id)


def _event(event_type: str, conv_id: str, req_id: str, **extra) -> dict:
    payload = {"type": event_type, "conversation_id": conv_id, "req_id": req_id}
    payload.update(extra)
    return payload


async def _fail(websocket, conv_id: str, req_id: str, message: str) -> None:
    from backend.orchestration.emit import emit

    try:
        await emit(websocket, _event("side_chat_error", conv_id, req_id, content=message))
    except Exception as exc:
        logger.warning("side_chat: 错误事件推送失败 conv=%s err=%r", conv_id, exc)


def resolve_max_tokens(config) -> int:
    try:
        value = int((config or {}).get("llm", {}).get("max_tokens") or 0)
    except Exception:
        value = 0
    return value if value > 0 else SIDE_CHAT_FALLBACK_MAX_TOKENS


def side_chat_tool_names(config=None) -> tuple[str, ...]:
    from backend.tools.web_tools import resolve_deepseek_web_credentials

    if resolve_deepseek_web_credentials(config or {})[0]:
        return SIDE_CHAT_TOOL_NAMES
    return tuple(name for name in SIDE_CHAT_TOOL_NAMES if name != SIDE_CHAT_WEB_SEARCH)


def build_side_chat_tools(config=None) -> list[dict]:
    from backend.tools import tool_registry

    schemas = []
    for name in side_chat_tool_names(config):
        tool = tool_registry.get(name)
        if tool is None:
            continue
        schemas.append(tool.get_openai_schema())
    return schemas


def bind_request_context(websocket, conv_id: str, memory, llm_manager, config,
                         workspace: str = "") -> None:
    from backend.core.context import (
        config_var,
        llm_manager_var,
        memory_var,
        parent_conv_id_var,
        workspace_var,
        ws_var,
    )

    if websocket is not None:
        ws_var.set(websocket)
    llm_manager_var.set(llm_manager)
    memory_var.set(memory)
    config_var.set(config or {})
    parent_conv_id_var.set(conv_id)
    workspace_var.set(os.path.abspath(workspace) if workspace else None)
    try:
        from backend.orchestration.delegate import subtask_role_var

        subtask_role_var.set(None)
    except Exception:
        pass


def _tool_error(message: str) -> str:
    from backend.orchestration.role_runner import _wrap_tool_result

    return _wrap_tool_result(json.dumps({"success": False, "message": message}, ensure_ascii=False))


async def run_tool_call(tool_call: dict, conv_id: str, config, memory, workspace: str,
                        tools_enabled: bool = False) -> str:
    from backend.orchestration.role_runner import _tool_result_limit, _truncate_tool_result
    from backend.tools import tool_registry
    from backend.tools.base import ToolResult

    func = tool_call.get("function") or {}
    from backend.tools.base import strip_tool_prefix

    name = strip_tool_prefix(str(func.get("name") or "").strip())
    if not tools_enabled:
        return _tool_error(
            "侧边咨询本轮未开启工具（用户关闭了咨询窗口的「工具」开关）："
            "不要调用工具，直接基于主对话内容与自身知识回答"
        )
    allowed = side_chat_tool_names(config)
    if name not in allowed:
        if name == SIDE_CHAT_WEB_SEARCH:
            return _tool_error(
                "侧边咨询：DeepSeek 网页搜索未开启（设置 → 高级设置 → DeepSeek 网页搜索），"
                "不要调用该工具；需要读取已知网址可用 web_fetch"
            )
        return _tool_error(
            f"侧边咨询只提供只读工具，不支持 {name or '未知工具'}；"
            f"可用：{'、'.join(allowed)}"
        )
    tool = tool_registry.get(name)
    if tool is None:
        return _tool_error(f"工具 {name} 未注册")
    try:
        args = json.loads(func.get("arguments") or "{}")
    except Exception as exc:
        return _tool_error(f"工具 {name} 参数 JSON 解析失败: {exc}。请修正 arguments 为合法 JSON 后重试")
    if not isinstance(args, dict):
        return _tool_error(f"工具 {name} 的 arguments 必须是 JSON 对象")
    try:
        result = await tool.execute(
            **args,
            __conv_id__=conv_id,
            __workspace__=workspace or "",
            __config__=config or {},
            __memory__=memory,
        )
    except Exception as exc:
        logger.warning("side_chat: conv=%s 工具 %s 执行异常: %r", conv_id, name, exc)
        result = ToolResult(success=False, message=f"工具执行异常: {exc}")
    return _truncate_tool_result(result.to_dict(), _tool_result_limit(config))


def compact_threshold(config) -> int:
    llm = (config or {}).get("llm") or {}
    try:
        base = int(llm.get("max_input_tokens") or 0)
    except (TypeError, ValueError):
        base = 0
    if base <= 0:
        base = SIDE_CHAT_COMPACT_DEFAULT_INPUT
    return max(1000, int(base * SIDE_CHAT_COMPACT_RATIO))


def accumulated_tokens(messages: list, prefix_len: int = 0) -> int:
    from backend.memory.store import _estimate_tokens

    total = 0
    for message in messages[prefix_len:]:
        total += _estimate_tokens(json.dumps(message, ensure_ascii=False))
    return total


def exceeds_compact_threshold(messages: list, prefix_len: int, threshold: int) -> bool:
    chars = 0
    for message in messages[prefix_len:]:
        chars += len(str(message.get("content") or ""))
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            chars += len(str(function.get("name") or "")) + len(str(function.get("arguments") or ""))
        if chars >= threshold:
            return accumulated_tokens(messages, prefix_len) >= threshold
    return False


async def _summarize_dropped(dropped: list, llm_manager, config) -> str:
    try:
        from backend.memory.summarizer import make_llm_summarizer

        summarizer = make_llm_summarizer(llm_manager, config or {})
    except Exception as exc:
        logger.warning("side_chat: 摘要器不可用，压缩降级: %r", exc)
        return ""
    slim = []
    total = 0
    for message in dropped:
        role = str(message.get("role") or "")
        content = str(message.get("content") or "").strip()
        if role == "assistant" and message.get("tool_calls"):
            calls = [
                {
                    "name": str((call.get("function") or {}).get("name") or ""),
                    "arguments": str((call.get("function") or {}).get("arguments") or ""),
                }
                for call in message.get("tool_calls") or []
            ]
            content = "工具调用：" + json.dumps(calls, ensure_ascii=False)
        elif role == "tool":
            content = "工具结果：" + content
        if not content:
            continue
        total += len(content)
        if total > SIDE_CHAT_COMPACT_INPUT_CAP:
            break
        slim.append({"role": role or "assistant", "content": content})
    if not slim:
        return ""
    try:
        return str(await summarizer(slim) or "").strip()
    except Exception as exc:
        logger.warning("side_chat: 摘要生成失败，压缩降级: %r", exc)
        return ""


def _compact_tail(head: str, summary: str, keep: dict | None) -> list[dict]:
    def build(body: str) -> list[dict]:
        tail = [{"role": "system", "content": head + body}]
        if keep:
            tail.append(keep)
        return tail

    if accumulated_tokens(build(summary)) <= SIDE_CHAT_COMPACT_TARGET_TOKENS:
        return build(summary)
    low, high = 0, len(summary)
    while low < high:
        mid = (low + high + 1) // 2
        if accumulated_tokens(build(summary[:mid])) <= SIDE_CHAT_COMPACT_TARGET_TOKENS:
            low = mid
        else:
            high = mid - 1
    return build(summary[:low])


async def compact_history(messages: list, prefix_len: int, llm_manager, config,
                          conv_id: str = "") -> tuple[list, bool]:
    from backend.orchestration.role_runner import validate_tool_message_pairs

    rest = list(messages[prefix_len:])
    keep_index = -1
    for index in range(len(rest) - 1, -1, -1):
        if str(rest[index].get("role") or "") == "user":
            keep_index = index
            break
    dropped = [item for index, item in enumerate(rest) if index != keep_index]
    if not dropped:
        return messages, False
    summary = await _summarize_dropped(dropped, llm_manager, config)
    head = SIDE_CHAT_COMPACT_NOTE if summary else SIDE_CHAT_COMPACT_NOTE + SIDE_CHAT_COMPACT_DEGRADE
    keep = rest[keep_index] if keep_index >= 0 else None
    compacted = list(messages[:prefix_len]) + _compact_tail(head, summary, keep)
    valid, reason = validate_tool_message_pairs(compacted)
    if not valid:
        logger.warning("side_chat: conv=%s 上下文压缩破坏工具配对，已放弃: %s", conv_id, reason)
        return messages, False
    logger.warning(
        "side_chat: conv=%s 上下文压缩 msgs %d→%d 摘要%d字%s",
        conv_id, len(messages), len(compacted), len(summary), "" if summary else "（降级）",
    )
    return compacted, True


async def run_tool_loop(websocket, conv_id: str, req_id: str, llm_manager, messages: list,
                        max_tokens: int, creds: tuple, config, memory,
                        workspace: str = "", tools_enabled: bool = False,
                        prefix_len: int = 1) -> tuple[str, int]:
    from backend.orchestration.role_runner import (
        _XML_LEAK_HARD_PROMPT,
        _XML_LEAK_RETRY_PROMPT,
        _is_unexecuted_toolcall_xml,
        _parse_xml_toolcalls,
        _sanitize_unexecuted_toolcall,
    )

    tools = build_side_chat_tools(config) if tools_enabled else []
    threshold = compact_threshold(config)
    reasoning_chars = 0
    last_text = ""
    rounds = 0
    leak_rounds = 0
    empty_rounds = 0
    truncated = False
    while rounds < SIDE_CHAT_TOOL_ROUNDS:
        if exceeds_compact_threshold(messages, prefix_len, threshold):
            messages, _ = await compact_history(messages, prefix_len, llm_manager, config, conv_id)
        meta: dict = {}
        text, reasoning, tool_calls = await stream_side_chat(
            websocket, conv_id, req_id, llm_manager, messages, max_tokens, creds,
            tools=tools, meta=meta,
        )
        reasoning_chars += len(reasoning)
        truncated = bool(meta.get("truncated"))
        leak_source = ""
        if _is_unexecuted_toolcall_xml(text):
            leak_source = text
        elif _is_unexecuted_toolcall_xml(reasoning):
            leak_source = reasoning
        if not tool_calls and leak_source:
            parsed = _parse_xml_toolcalls(leak_source)
            complete = [tc for tc in parsed if tc.get("complete", True)]
            if tools_enabled and parsed and len(complete) == len(parsed):
                logger.warning(
                    "side_chat: conv=%s 文本工具调用泄漏 → 提取 %d 个完整调用转为真实执行",
                    conv_id, len(complete),
                )
                tool_calls = complete
                text = _sanitize_unexecuted_toolcall(text)
                reasoning = _sanitize_unexecuted_toolcall(reasoning)
            else:
                leak_rounds += 1
                logger.warning(
                    "side_chat: conv=%s 文本工具调用泄漏 rounds=%d parsed=%d tools=%s",
                    conv_id, leak_rounds, len(parsed), tools_enabled,
                )
                if leak_rounds > SIDE_CHAT_LEAK_RETRY:
                    return (_clean_side_chat_reply(text) or SIDE_CHAT_LEAK_NOTE), reasoning_chars
                hint = (
                    _XML_LEAK_HARD_PROMPT if leak_rounds >= SIDE_CHAT_LEAK_RETRY
                    else _XML_LEAK_RETRY_PROMPT + leak_source[:400]
                )
                messages.append({"role": "system", "content": hint})
                continue
        if text.strip() and not _is_unexecuted_toolcall_xml(text):
            last_text = text
        if not tool_calls:
            body = _clean_side_chat_reply(text.strip() or last_text.strip())
            if body:
                return body, reasoning_chars
            if empty_rounds >= SIDE_CHAT_EMPTY_RETRY:
                logger.warning(
                    "side_chat: conv=%s req=%s 空正文且重试 %d 次仍为空"
                    "（reasoning=%d 字 truncated=%s）→ 回推明确提示",
                    conv_id, req_id, SIDE_CHAT_EMPTY_RETRY, len(reasoning), truncated,
                )
                return _empty_reply_note(truncated), reasoning_chars
            empty_rounds += 1
            logger.warning(
                "side_chat: conv=%s req=%s 空正文（reasoning=%d 字 truncated=%s）"
                "→ 注入提示重试 %d/%d",
                conv_id, req_id, len(reasoning), truncated,
                empty_rounds, SIDE_CHAT_EMPTY_RETRY,
            )
            messages.append({
                "role": "system",
                "content": SIDE_CHAT_TRUNCATED_RETRY_PROMPT if truncated
                else SIDE_CHAT_EMPTY_RETRY_PROMPT,
            })
            continue
        tool_calls = [
            {
                "id": str(tc.get("id") or "").strip() or f"call_sc_{rounds}_{index}",
                "type": "function",
                "function": tc.get("function") or {},
            }
            for index, tc in enumerate(tool_calls)
        ]
        assistant_msg = {"role": "assistant", "content": text, "tool_calls": tool_calls}
        if reasoning:
            assistant_msg["reasoning_content"] = reasoning
        messages.append(assistant_msg)
        for tool_call in tool_calls:
            content = await run_tool_call(
                tool_call, conv_id, config, memory, workspace, tools_enabled,
            )
            messages.append({
                "role": "tool",
                "tool_call_id": str(tool_call.get("id") or ""),
                "content": content,
            })
        rounds += 1
    if exceeds_compact_threshold(messages, prefix_len, threshold):
        messages, _ = await compact_history(messages, prefix_len, llm_manager, config, conv_id)
    messages.append({"role": "system", "content": SIDE_CHAT_FINAL_NOTE})
    while True:
        meta = {}
        text, reasoning, tool_calls = await stream_side_chat(
            websocket, conv_id, req_id, llm_manager, messages, max_tokens, creds,
            tools=[], meta=meta,
        )
        reasoning_chars += len(reasoning)
        truncated = bool(meta.get("truncated"))
        if tool_calls:
            logger.warning(
                "side_chat: conv=%s 收尾轮仍请求 %d 个工具调用，已忽略",
                conv_id, len(tool_calls),
            )
        body = _clean_side_chat_reply(text.strip() or last_text.strip())
        if body:
            return body, reasoning_chars
        if empty_rounds >= SIDE_CHAT_EMPTY_RETRY:
            logger.warning(
                "side_chat: conv=%s req=%s 收尾轮空正文且重试 %d 次仍为空"
                "（reasoning=%d 字 truncated=%s）→ 回推明确提示",
                conv_id, req_id, SIDE_CHAT_EMPTY_RETRY, len(reasoning), truncated,
            )
            return _empty_reply_note(truncated), reasoning_chars
        empty_rounds += 1
        logger.warning(
            "side_chat: conv=%s req=%s 收尾轮空正文（reasoning=%d 字 truncated=%s）"
            "→ 注入提示重试 %d/%d",
            conv_id, req_id, len(reasoning), truncated,
            empty_rounds, SIDE_CHAT_EMPTY_RETRY,
        )
        messages.append({
            "role": "system",
            "content": SIDE_CHAT_TRUNCATED_RETRY_PROMPT if truncated
            else SIDE_CHAT_EMPTY_RETRY_PROMPT,
        })


async def stream_side_chat(websocket, conv_id: str, req_id: str, llm_manager,
                           messages: list, max_tokens: int, creds: tuple,
                           tools: list | None = None,
                           meta: dict | None = None) -> tuple[str, str, list]:
    from backend.memory.llm_call import LLMStreamError, _creds_kwargs
    from backend.orchestration.emit import emit
    from backend.orchestration.role_runner import (
        _is_unexecuted_toolcall_xml,
        _leak_prefix_start,
        _leak_tag_start,
    )

    text_chunks: list[str] = []
    text_acc = ""
    text_pushed = 0
    text_scanned = 0
    text_stopped = False
    text_held = ""
    reasoning_acc = ""
    reasoning_pushed = 0
    reasoning_scanned = 0
    reasoning_stopped = False
    reasoning_held = ""
    tool_calls: list = []
    truncated = False
    finish_reason = ""
    buffer = ""
    buffer_kind = ""
    flush_at = 0.0

    async def flush() -> None:
        nonlocal buffer, flush_at
        if not buffer:
            return
        await emit(websocket, _event(
            "side_chat_delta", conv_id, req_id, kind=buffer_kind, delta=buffer,
        ))
        buffer = ""
        flush_at = time.perf_counter() + SIDE_CHAT_FLUSH_INTERVAL

    async def push(kind: str, delta: str) -> None:
        nonlocal buffer, buffer_kind, flush_at
        if buffer_kind != kind:
            await flush()
            buffer_kind = kind
        if not buffer:
            flush_at = time.perf_counter() + SIDE_CHAT_FLUSH_INTERVAL
        buffer += delta
        if len(buffer) >= SIDE_CHAT_FLUSH_CHARS or time.perf_counter() >= flush_at:
            await flush()

    async def push_guarded(kind: str, acc: str) -> None:
        nonlocal text_pushed, text_scanned, text_stopped, text_held
        nonlocal reasoning_pushed, reasoning_scanned, reasoning_stopped, reasoning_held
        if kind == "content":
            pushed, scanned, stopped = text_pushed, text_scanned, text_stopped
        else:
            pushed, scanned, stopped = reasoning_pushed, reasoning_scanned, reasoning_stopped
        if stopped:
            return
        held = ""
        scan_from = max(0, scanned - 96)
        start = _leak_tag_start(acc[scan_from:])
        if start is not None:
            start += scan_from
            safe, stopped = acc[:start], True
        else:
            prefix = _leak_prefix_start(acc)
            if prefix is None:
                safe, scanned = acc, len(acc)
            else:
                safe, held, scanned = acc[:prefix], acc[prefix:], prefix
        if len(safe) > pushed:
            await push(kind, safe[pushed:])
            pushed = len(safe)
        if kind == "content":
            text_pushed, text_scanned, text_stopped, text_held = pushed, scanned, stopped, held
        else:
            reasoning_pushed, reasoning_scanned, reasoning_stopped, reasoning_held = (
                pushed, scanned, stopped, held)

    async for evt in llm_manager.stream_chat_with_tools(
        messages=messages, tools=tools or [], max_tokens=max_tokens, **_creds_kwargs(creds)
    ):
        if not evt:
            continue
        kind = evt[0]
        value = evt[1]
        if kind == "reasoning":
            delta = str(value or "")
            if delta:
                reasoning_acc += delta
                await push_guarded("reasoning", reasoning_acc)
        elif kind == "content":
            delta = str(value or "")
            if delta:
                text_acc += delta
                await push_guarded("content", text_acc)
        elif kind == "text":
            full = str(value or "")
            if full and not text_acc:
                text_chunks.append(full)
        elif kind == "tool_calls":
            tool_calls = list(value or [])
        elif kind == "truncated":
            truncated = True
        elif kind == "finish_reason":
            finish_reason = str(value or "")
            if finish_reason == "length":
                truncated = True
        elif kind == "stream_error":
            await flush()
            raise LLMStreamError(str(value or "流式响应错误"))

    if text_held and not text_stopped:
        if _is_unexecuted_toolcall_xml(text_acc):
            text_stopped = True
        else:
            await push("content", text_held)
        text_held = ""
    if reasoning_held and not reasoning_stopped:
        if _is_unexecuted_toolcall_xml(reasoning_acc):
            reasoning_stopped = True
        else:
            await push("reasoning", reasoning_held)
        reasoning_held = ""
    await flush()
    if meta is not None:
        meta["truncated"] = truncated
        meta["finish_reason"] = finish_reason
    return (text_acc or "".join(text_chunks)), reasoning_acc, tool_calls


def _clean_side_chat_reply(text: str) -> str:
    from backend.orchestration.role_runner import (
        _is_unexecuted_toolcall_xml,
        _sanitize_unexecuted_toolcall,
        _strip_thinking_blocks,
    )

    body = str(text or "").strip()
    if not body:
        return ""
    body = _strip_thinking_blocks(body)
    if not _is_unexecuted_toolcall_xml(body):
        return body
    cleaned = _sanitize_unexecuted_toolcall(body).strip()
    return (cleaned + SIDE_CHAT_LEAK_NOTE) if cleaned else SIDE_CHAT_LEAK_NOTE


def _empty_reply_note(truncated: bool) -> str:
    return SIDE_CHAT_TRUNCATED_NOTE if truncated else SIDE_CHAT_EMPTY_NOTE


async def handle_side_chat(websocket, msg: dict, memory, llm_manager, config=None, store=None,
                           workspace: str = "") -> None:
    from backend.orchestration.emit import emit

    conv_id = str(msg.get("conversation_id") or "").strip()
    req_id = str(msg.get("req_id") or "")
    history = _normalize_history(msg.get("messages"))
    if not conv_id:
        await _fail(websocket, conv_id, req_id, "缺少会话 id，无法开启侧边咨询")
        return
    if memory is None or llm_manager is None:
        await _fail(websocket, conv_id, req_id, "后端未完成初始化，请稍后重试")
        return
    if not history:
        await _fail(websocket, conv_id, req_id, "请先输入问题")
        return
    started_at = time.time()
    tools_enabled = msg.get("tools") is True
    try:
        role = resolve_target_role(store, conv_id)
        creds = resolve_creds(memory, conv_id, config, llm_manager, role)
        bind_request_context(websocket, conv_id, memory, llm_manager, config, workspace)
        snapshot, anchor_id = build_snapshot(memory, conv_id)
        system_prompt = build_system_prompt()
        if not tools_enabled:
            system_prompt = f"{system_prompt}\n\n{SIDE_CHAT_TOOLS_OFF_NOTE}"
        messages = build_messages(history, system_prompt, snapshot)
        prefix_len = 3 if snapshot else 1
        text, reasoning_chars = await run_tool_loop(
            websocket, conv_id, req_id, llm_manager, messages,
            resolve_max_tokens(config), creds, config, memory, workspace,
            tools_enabled=tools_enabled, prefix_len=prefix_len,
        )
    except Exception as exc:
        logger.warning("side_chat: conv=%s 调用失败: %r", conv_id, exc)
        await _fail(websocket, conv_id, req_id, f"侧边咨询调用失败：{exc}")
        return
    text = str(text or "").strip()
    if not text:
        logger.warning(
            "side_chat: conv=%s req=%s 空正文（model=%s reasoning_chars=%d）→ 回推错误",
            conv_id, req_id, creds[0], reasoning_chars,
        )
        await _fail(websocket, conv_id, req_id, "侧边咨询未返回内容，请重试")
        return
    await emit(websocket, _event(
        "side_chat_done",
        conv_id,
        req_id,
        content=text,
        role=role,
        model=creds[0],
        anchor_msg_id=anchor_id,
        reasoning_chars=reasoning_chars,
        elapsed_ms=int((time.time() - started_at) * 1000),
    ))


async def run_side_chat(websocket, msg: dict, memory, llm_manager, config=None, store=None,
                        workspace: str = "") -> None:
    try:
        await handle_side_chat(websocket, msg, memory, llm_manager, config, store, workspace)
    except asyncio.CancelledError:
        logger.info(
            "side_chat: 用户中止 conv=%s req=%s",
            str(msg.get("conversation_id") or ""),
            str(msg.get("req_id") or ""),
        )
        raise
    except Exception as exc:
        logger.warning(
            "side_chat: 处理异常 conv=%s err=%r",
            str(msg.get("conversation_id") or ""),
            exc,
        )
