import re

INJECTED_BLOCK_SPECS = (
    {"key": "time", "xml_tag": "sys_msg"},
    {"key": "collab-speaker", "line_pattern": r"【协作角色「[^」\n]{1,40}」发言[^】]{0,24}】[ \t]*\n?"},
    {"key": "history-addressee", "line_pattern": r"【历史消息：用户当时对「[^」\n]{1,40}」说[^】]{0,48}】[ \t]*\n?"},
)

_TAGS = [s["xml_tag"] for s in INJECTED_BLOCK_SPECS if s.get("xml_tag")]
_LINES = [s["line_pattern"] for s in INJECTED_BLOCK_SPECS if s.get("line_pattern")]
_TAG_ALT = "|".join(_TAGS)

_CLOSED_BLOCK_RE = re.compile(rf"<({_TAG_ALT})>[\s\S]*?</\1>[ \t]*\n?", re.I)
_OPEN_BLOCK_RE = re.compile(rf"<({_TAG_ALT})>[\s\S]*$", re.I)
_LINE_MARK_RE = re.compile("|".join(_LINES), re.M)
_FENCED_RE = re.compile(r"(```[\s\S]*?```|`[^`\n]*`)")


def _strip_segment(seg: str) -> str:
    if not seg:
        return seg
    seg = _CLOSED_BLOCK_RE.sub("", seg)
    seg = _LINE_MARK_RE.sub("", seg)
    return _OPEN_BLOCK_RE.sub("", seg)


def strip_injected_blocks(text: str) -> str:
    if not text:
        return text
    parts = _FENCED_RE.split(text)
    out = []
    for i, part in enumerate(parts):
        out.append(part if i % 2 else _strip_segment(part))
    return "".join(out)
