# app/utils/redact.py
"""统一密钥脱敏：供 file_upload_service / scanning / code bundle 共用。

分隔符同时支持 : 与 =（修复旧版只认 = 的冒号漏遮）；
私钥块整段替换；JWT 替换；幂等；解码失败（二进制）原样返回。
"""
from __future__ import annotations

import re

_SECRET_ASSIGN_RE = re.compile(
    r"(?P<key>[A-Za-z0-9_]*(?:api[_-]?key|secret|token|password|passwd|pwd|"
    r"access[_-]?key|secret[_-]?key|private[_-]?key|auth)[A-Za-z0-9_]*)"
    r"(?P<sep>\s*[:=]\s*)(?P<q>[\"'])?(?P<val>[^\s\"',;)}\]]+)",
    re.IGNORECASE,
)
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")


def _sub(m):
    return "%s%s***" % (m.group("key"), m.group("sep"))


def redact_text(text: str) -> str:
    if not text:
        return text
    text = _PRIVATE_KEY_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    text = _JWT_RE.sub("[REDACTED_JWT]", text)
    return _SECRET_ASSIGN_RE.sub(_sub, text)


def redact_bytes(content: bytes) -> bytes:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    return redact_text(text).encode("utf-8")