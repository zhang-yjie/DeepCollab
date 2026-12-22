import json


ANTHROPIC_VERSION = "2023-06-01"

_THINKING_BUDGETS = {"low": 2048, "high": 8192, "max": 16384}
_MIN_THINKING_BUDGET = 2048

_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "pause_turn": "stop",
    "refusal": "stop",
}


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def messages_url(base_url: str) -> str:
    u = str(base_url or "").strip().rstrip("/")
    if not u:
        raise ValueError("缺少 Anthropic API 地址（base_url）")
    if u.endswith("/messages"):
        return u
    if u.endswith("/v1"):
        return u + "/messages"
    return u + "/v1/messages"


def build_headers(
    api_key: str,
    user_agent: str = "",
    session_headers: dict | None = None,
    stream: bool = False,
) -> dict:
    key = str(api_key or "")
    headers = {
        "x-api-key": key,
        "Authorization": f"Bearer {key}",
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
        "accept": "text/event-stream" if stream else "application/json",
    }
    if user_agent:
        headers["User-Agent"] = user_agent
    for k, v in (session_headers or {}).items():
        headers[str(k)] = str(v)
    return headers


def thinking_kwargs(reasoning_effort: str | None, max_tokens) -> dict:
    effort = str(reasoning_effort or "").strip().lower()
    if not effort:
        return {}
    if effort == "none":
        return {"thinking": {"type": "disabled"}}
    budget_cap = _THINKING_BUDGETS.get(effort)
    if budget_cap is None:
        return {}
    out: dict = {"output_config": {"effort": effort}}
    limit = _int(max_tokens)
    if limit > 0:
        budget = min(budget_cap, limit - 1)
        if budget >= _MIN_THINKING_BUDGET:
            out["thinking"] = {"type": "enabled", "budget_tokens": budget}
    return out


def _image_block(raw) -> dict | None:
    url = ""
    if isinstance(raw, str):
        url = raw
    elif isinstance(raw, dict):
        if raw.get("type") == "base64" and raw.get("data"):
            return {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": str(raw.get("media_type") or "image/png"),
                    "data": str(raw.get("data") or ""),
                },
            }
        url = str(raw.get("url") or "")
    if not url:
        return None
    if url.startswith("data:"):
        head, _, data = url.partition(",")
        if not data:
            return None
        media = head[5:].split(";")[0] or "image/png"
        return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _content_blocks(content, images=None) -> list[dict]:
    blocks: list[dict] = []
    if isinstance(content, str):
        if content:
            blocks.append({"type": "text", "text": content})
    elif isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = str(part.get("type") or "text")
            if ptype == "text":
                txt = part.get("text")
                if isinstance(txt, str) and txt:
                    blocks.append({"type": "text", "text": txt})
            elif ptype == "image_url":
                blk = _image_block(part.get("image_url"))
                if blk:
                    blocks.append(blk)
            elif ptype == "image":
                blk = _image_block(part.get("source") or part)
                if blk:
                    blocks.append(blk)
    for img in images or []:
        blk = _image_block(img)
        if blk:
            blocks.append(blk)
    return blocks


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _append(out: list[dict], role: str, blocks: list[dict]) -> list[dict]:
    if not blocks:
        return out
    if out and out[-1].get("role") == role:
        out[-1]["content"] = list(out[-1].get("content") or []) + list(blocks)
        return out
    out.append({"role": role, "content": list(blocks)})
    return out


def to_anthropic_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    out: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        content = m.get("content")
        if role in ("system", "developer", "other_assistant"):
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(
                    str(p.get("text") or "")
                    for p in content
                    if isinstance(p, dict) and p.get("text")
                )
            else:
                text = ""
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            payload = content if isinstance(content, str) else json.dumps(
                content, ensure_ascii=False)
            out = _append(out, "user", [{
                "type": "tool_result",
                "tool_use_id": str(m.get("tool_call_id") or ""),
                "content": payload,
            }])
            continue
        if role == "assistant":
            blocks = _content_blocks(content)
            for tc in (m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(fn.get("name") or "")
                if not name:
                    continue
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or ""),
                    "name": name,
                    "input": _parse_args(fn.get("arguments")),
                })
            out = _append(out, "assistant", blocks)
            continue
        blocks = _content_blocks(content, m.get("images"))
        out = _append(out, "user", blocks)
    return "\n\n".join(system_parts), out


def to_anthropic_tools(tools: list[dict]) -> list[dict]:
    out: list[dict] = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        fn = t.get("function")
        if not isinstance(fn, dict):
            fn = t
        name = str(fn.get("name") or "")
        if not name:
            continue
        schema = fn.get("parameters")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        out.append({
            "name": name,
            "description": str(fn.get("description") or ""),
            "input_schema": schema,
        })
    return out


def build_payload(
    *,
    messages: list[dict],
    model: str,
    max_tokens,
    tools: list[dict] | None = None,
    temperature: float | None = None,
    reasoning_effort: str | None = None,
    stream: bool = False,
) -> dict:
    system_text, msgs = to_anthropic_messages(messages)
    limit = max(1, _int(max_tokens) or 1)
    payload: dict = {
        "model": str(model or ""),
        "max_tokens": limit,
        "messages": msgs,
    }
    if system_text:
        payload["system"] = system_text
    if temperature is not None:
        try:
            payload["temperature"] = max(0.0, min(1.0, float(temperature)))
        except (TypeError, ValueError):
            pass
    payload.update(thinking_kwargs(reasoning_effort, limit))
    tool_defs = to_anthropic_tools(tools or [])
    if tool_defs:
        payload["tools"] = tool_defs
    if stream:
        payload["stream"] = True
    return payload


def translate_usage(usage) -> dict | None:
    if not isinstance(usage, dict):
        return None
    inp = _int(usage.get("input_tokens"))
    out = _int(usage.get("output_tokens"))
    read = _int(usage.get("cache_read_input_tokens"))
    created = _int(usage.get("cache_creation_input_tokens"))
    if not (inp or out or read or created):
        return None
    prompt = inp + read + created
    return {
        "prompt_tokens": prompt,
        "completion_tokens": out,
        "total_tokens": prompt + out,
        "prompt_cache_hit_tokens": read,
        "prompt_cache_miss_tokens": inp + created,
        "reasoning_tokens": 0,
    }


def merge_usage(base: dict | None, extra: dict | None) -> dict | None:
    if not extra:
        return base
    if not base:
        return extra
    out = dict(base)
    for k, v in extra.items():
        out[k] = max(_int(out.get(k)), _int(v))
    out["total_tokens"] = _int(out.get("prompt_tokens")) + _int(out.get("completion_tokens"))
    return out


def finish_reason_of(stop_reason) -> str | None:
    sr = str(stop_reason or "").strip()
    if not sr:
        return None
    return _STOP_REASON_MAP.get(sr, "stop")


def parse_message(data) -> tuple[str, str, list[dict], dict | None]:
    if not isinstance(data, dict):
        return "", "", [], None
    texts: list[str] = []
    reasons: list[str] = []
    tool_calls: list[dict] = []
    for blk in data.get("content") or []:
        if not isinstance(blk, dict):
            continue
        btype = str(blk.get("type") or "")
        if btype == "text":
            if isinstance(blk.get("text"), str) and blk["text"]:
                texts.append(blk["text"])
        elif btype == "thinking":
            if isinstance(blk.get("thinking"), str) and blk["thinking"]:
                reasons.append(blk["thinking"])
        elif btype == "tool_use":
            tool_calls.append({
                "id": str(blk.get("id") or ""),
                "type": "function",
                "function": {
                    "name": str(blk.get("name") or ""),
                    "arguments": json.dumps(
                        blk.get("input") if isinstance(blk.get("input"), dict) else {},
                        ensure_ascii=False,
                    ),
                },
            })
    return "".join(texts), "".join(reasons), tool_calls, translate_usage(data.get("usage"))


class AnthropicStream:
    def __init__(self, response):
        self._response = response
        self._closed = False

    async def _sse(self):
        event_name = ""
        data_lines: list[str] = []
        async for line in self._response.aiter_lines():
            if not line:
                if data_lines:
                    yield event_name, "\n".join(data_lines)
                event_name = ""
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            yield event_name, "\n".join(data_lines)

    async def __aiter__(self):
        async for name, raw in self._sse():
            if not raw or raw == "[DONE]":
                continue
            try:
                payload = json.loads(raw)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            etype = str(payload.get("type") or name or "")
            if etype == "error":
                err = payload.get("error")
                if isinstance(err, dict):
                    msg = f"{err.get('type') or ''} {err.get('message') or ''}".strip()
                else:
                    msg = str(err or "")[:300]
                yield {"type": "error", "message": msg or raw[:300]}
                return
            if not payload.get("type"):
                payload = {**payload, "type": etype}
            yield payload

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._response.aclose()
        except Exception:
            pass
