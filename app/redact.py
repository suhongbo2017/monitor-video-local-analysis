"""错误信息脱敏：任何对外返回/写入日志的文本都不得包含密钥、token 或带签名的 URL。"""

from __future__ import annotations

import re
from typing import Iterable

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_ACCESS_TOKEN_RE = re.compile(r"\bAt_[A-Za-z0-9_\-]{6,}")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+")


def redact_text(text: object, secrets: Iterable[str] = (), limit: int = 600) -> str:
    value = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 4:
            value = value.replace(secret, "<redacted>")
    value = _URL_RE.sub("https://<redacted>", value)
    value = _ACCESS_TOKEN_RE.sub("At_<redacted>", value)
    value = _BEARER_RE.sub("Bearer <redacted>", value)
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[: max(0, limit - 1)] + "…"
    return value


def stderr_tail(stderr: bytes | str | None, lines: int = 3) -> str:
    if stderr is None:
        return ""
    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", errors="replace")
    else:
        text = stderr
    parts = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(parts[-lines:])
