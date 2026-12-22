"""凭据脱敏负向测试（自 live e2e 抽取，引擎无关）。"""

from __future__ import annotations

import re

_PATTERN_SCRUB = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b"),
    re.compile(r"(?i)\b(api[_-]?key)\s*[:=]\s*\S+"),
]


def redact(text: str, secrets: list[str]) -> str:
    if not text:
        return text or ""
    out = text
    for s in secrets:
        if s:
            out = out.replace(s, "***REDACTED***")
    for pat in _PATTERN_SCRUB:
        out = pat.sub("***REDACTED***", out)
    return out


def test_redaction_negative():
    fake = "sk-fake-test-abcdefghijklmnop"
    secrets = [fake]
    logs = [
        f"provider key={fake} ok",
        "Authorization: Bearer ABC1234567890XYZ",
        f"api_key:{fake}",
        None,
    ]
    out = "\n".join(redact(str(x), secrets) for x in logs)
    assert fake not in out
    assert "***REDACTED***" in out
    assert "Bearer ABC1234567890XYZ" not in out
    assert "api_key:sk-fake" not in out
