"""错误信息脱敏：任何对外返回/写入日志的文本都不得包含密钥、token 或带签名的 URL。"""

from __future__ import annotations

import re
from typing import Iterable

_URL_RE = re.compile(
    r"(https?|rtsp|rtsps|rtmp)://[^\s\"'<>]+", re.IGNORECASE
)
_ACCESS_TOKEN_RE = re.compile(r"\bAt_[A-Za-z0-9_\-]{6,}")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]+")


def redact_text(text: object, secrets: Iterable[str] = (), limit: int = 600) -> str:
    value = str(text or "")
    # 先整体替换 URL（含 rtsp://user:pass@host），避免密码先被替换后破坏 URL 匹配。
    value = _URL_RE.sub(lambda match: f"{match.group(1).lower()}://<redacted>", value)
    for secret in secrets:
        if secret:
            value = value.replace(str(secret), "<redacted>")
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
