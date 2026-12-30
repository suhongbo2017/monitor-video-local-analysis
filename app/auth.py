"""单管理员访问认证：加盐口令哈希、内存会话、失败限速与局域网访问策略。

设计目标：
- 未设置密码时：仅本机模式保持开放；局域网监听仅允许回环地址访问/初始化，远程客户端锁定。
- 设置密码后：所有 /api、/media 请求都必须携带有效会话 Cookie；本机同样需要登录。
- 密码只保存 PBKDF2-HMAC-SHA256 哈希；会话仅存进程内存，重启后需重新登录；
  密码重置（修改文件 version_id）会让旧会话立即失效。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .network import is_lan_bind, is_loopback_host
from .timeutil import utc_now

SESSION_COOKIE = "monitor_session"
PBKDF2_ITERATIONS = 210_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
LOGIN_FAIL_WINDOW_SEC = 300.0
LOGIN_MAX_FAILURES = 5
_AUTH_FILE_VERSION = 1


class AuthError(ValueError):
    """认证配置校验错误。"""


class AuthManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._failures: dict[str, list[float]] = {}

    @property
    def path(self) -> Path:
        return self.settings.data_dir / "auth.json"

    def update_settings(self, settings: Settings) -> None:
        old = self.path
        self.settings = settings
        if old != self.path:
            with self._lock:
                self._sessions.clear()
                self._failures.clear()

    # ---------------- 口令文件 ----------------

    @property
    def initialized(self) -> bool:
        return self.path.is_file()

    @staticmethod
    def validate_password(password: str) -> str:
        if not isinstance(password, str):
            raise AuthError("密码格式无效")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise AuthError(f"管理员密码至少需要 {MIN_PASSWORD_LENGTH} 个字符")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise AuthError(f"管理员密码不能超过 {MAX_PASSWORD_LENGTH} 个字符")
        if not password.strip():
            raise AuthError("管理员密码不能全为空白字符")
        return password

    def _read_record(self) -> dict[str, Any] | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        required = ("version_id", "salt", "hash", "iterations")
        if not all(key in data for key in required):
            return None
        return data

    def _write_record(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(record, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".auth.", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _b64e(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode("ascii")

    @staticmethod
    def _b64d(text: str) -> bytes:
        return base64.urlsafe_b64decode(text.encode("ascii"))

    def set_password(self, password: str) -> dict[str, Any]:
        password = self.validate_password(password)
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
        )
        record = {
            "version": _AUTH_FILE_VERSION,
            "version_id": secrets.token_hex(16),
            "iterations": PBKDF2_ITERATIONS,
            "salt": self._b64e(salt),
            "hash": self._b64e(digest),
            "updated_at": utc_now(),
        }
        with self._lock:
            self._write_record(record)
            self._sessions.clear()
            self._failures.clear()
        return record

    def verify_password(self, password: str) -> bool:
        record = self._read_record()
        if record is None:
            return False
        try:
            iterations = int(record.get("iterations", 0))
            if not (50_000 <= iterations <= 2_000_000):
                return False
            salt = self._b64d(str(record["salt"]))
            expected = self._b64d(str(record["hash"]))
            actual = hashlib.pbkdf2_hmac(
                "sha256", str(password).encode("utf-8"), salt, iterations
            )
        except (KeyError, TypeError, ValueError):
            return False
        return hmac.compare_digest(actual, expected)

    def change_password(self, current_password: str, new_password: str) -> bool:
        if not self.verify_password(current_password):
            return False
        self.set_password(new_password)
        return True

    # ---------------- 会话 ----------------

    @property
    def session_ttl_seconds(self) -> int:
        return int(self.settings.auth_session_ttl_hours) * 3600

    def create_session(self) -> str:
        record = self._read_record()
        if record is None:
            raise AuthError("管理员密码尚未设置，无法创建会话")
        version_id = str(record.get("version_id") or "")
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._purge_sessions_locked(now)
            self._sessions[token] = {
                "created_at": now,
                "expires_at": now + self.session_ttl_seconds,
                "version_id": version_id,
            }
        return token

    def revoke_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(str(token), None)

    def clear_sessions(self) -> None:
        with self._lock:
            self._sessions.clear()

    def session_valid(self, token: str | None) -> bool:
        if not token:
            return False
        record = self._read_record()
        if record is None:
            return False
        current_version = str(record.get("version_id") or "")
        now = time.time()
        with self._lock:
            self._purge_sessions_locked(now)
            session = self._sessions.get(str(token))
            if not session:
                return False
            if session.get("expires_at", 0) <= now:
                self._sessions.pop(str(token), None)
                return False
            if session.get("version_id") != current_version:
                self._sessions.pop(str(token), None)
                return False
            return True

    def _purge_sessions_locked(self, now: float) -> None:
        expired = [
            key
            for key, session in self._sessions.items()
            if float(session.get("expires_at", 0)) <= now
        ]
        for key in expired:
            self._sessions.pop(key, None)

    # ---------------- 登录限速 ----------------

    def login_retry_after(self, key: str) -> float:
        now = time.time()
        with self._lock:
            times = [
                ts
                for ts in self._failures.get(str(key), [])
                if now - ts < LOGIN_FAIL_WINDOW_SEC
            ]
            if times:
                self._failures[str(key)] = times
            else:
                self._failures.pop(str(key), None)
            if len(times) >= LOGIN_MAX_FAILURES:
                return max(1.0, LOGIN_FAIL_WINDOW_SEC - (now - times[0]))
            return 0.0

    def record_login_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            times = [
                ts
                for ts in self._failures.get(str(key), [])
                if now - ts < LOGIN_FAIL_WINDOW_SEC
            ]
            times.append(now)
            self._failures[str(key)] = times[-LOGIN_MAX_FAILURES * 2 :]

    def clear_login_failures(self, key: str) -> None:
        with self._lock:
            self._failures.pop(str(key), None)

    # ---------------- 访问策略 ----------------

    def access_status(
        self,
        *,
        client_host: str | None,
        token: str | None,
    ) -> dict[str, Any]:
        initialized = self.initialized
        authenticated = self.session_valid(token)
        lan_mode = is_lan_bind(self.settings.host)
        loopback = is_loopback_host(client_host)

        if initialized:
            access_granted = authenticated
            login_required = not authenticated
            setup_required = False
            locked_reason = None if authenticated else "login_required"
        elif lan_mode:
            # 局域网监听且尚未设置密码：仅服务器本机可用于初始化，远程客户端锁定
            access_granted = loopback
            login_required = False
            setup_required = True
            locked_reason = None if loopback else "setup_on_host_required"
        else:
            access_granted = True
            login_required = False
            setup_required = False
            locked_reason = None

        return {
            "initialized": initialized,
            "authenticated": authenticated,
            "login_required": login_required,
            "setup_required": setup_required,
            "can_setup": (not initialized) and loopback,
            "access_granted": access_granted,
            "locked_reason": locked_reason,
            "lan_mode": lan_mode,
            "loopback": loopback,
            "client_ip": str(client_host or ""),
            "listen_host": self.settings.host,
            "port": self.settings.port,
            "session_ttl_hours": int(self.settings.auth_session_ttl_hours),
        }
