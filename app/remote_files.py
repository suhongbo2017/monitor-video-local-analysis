"""VPS 上 MiBeeNvr 录像文件的 SSH 存在性校验与兜底删除。

仅允许操作 `MIBEENVR_REMOTE_STORAGE_DIR`（默认 `/var/lib/mibee-nvr`）内、
扩展名为视频文件的路径，禁止触碰目录、数据库、YAML 配置或其它文件。
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import PurePosixPath
from typing import Protocol

from .config import Settings
from .redact import redact_text, stderr_tail
from .security import ALLOWED_VIDEO_EXTENSIONS


class RemoteFilesError(RuntimeError):
    """SSH 校验/删除 VPS 录像文件失败（消息已脱敏）。"""


class RemoteFiles(Protocol):
    def exists(self, path: str) -> bool: ...

    def remove(self, path: str) -> None: ...

    def existing_many(self, paths: list[str]) -> list[str]: ...

    def remove_many(self, paths: list[str]) -> None: ...


def _creation_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


class SshRemoteFiles:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._secrets = tuple(secret for secret in (settings.mibeenvr_password,) if secret)

    def validate_path(self, path: str) -> str:
        raw = str(path or "").strip()
        root = (self.settings.mibeenvr_remote_storage_dir or "/var/lib/mibee-nvr").rstrip("/") or "/"
        if not raw or "\x00" in raw or "\\" in raw:
            raise RemoteFilesError("远端录像文件路径非法")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise RemoteFilesError("远端录像文件路径包含非法控制字符")
        candidate = PurePosixPath(raw)
        if not candidate.is_absolute() or ".." in candidate.parts:
            raise RemoteFilesError("远端录像文件路径越界")
        normalized = str(candidate)
        if not normalized.startswith(root.rstrip("/") + "/"):
            raise RemoteFilesError("远端录像文件不在允许的 VPS 录像存储目录内")
        if candidate.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
            raise RemoteFilesError("拒绝操作非录像文件（仅允许删除录像文件）")
        return normalized

    def _run(self, command: str, *, action: str) -> subprocess.CompletedProcess[bytes]:
        ssh = self.settings.mibeenvr_tunnel_ssh_binary.strip() or "ssh"
        host = self.settings.mibeenvr_tunnel_host
        user = self.settings.mibeenvr_tunnel_user
        destination = f"{user}@{host}"
        argv = [
            ssh,
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=1",
            destination,
            command,
        ]
        try:
            return subprocess.run(
                argv,
                capture_output=True,
                timeout=25,
                creationflags=_creation_flags(),
            )
        except FileNotFoundError as exc:
            raise RemoteFilesError(f"无法执行 ssh 以{action} VPS 录像文件：ssh 不存在") from exc
        except subprocess.TimeoutExpired as exc:
            raise RemoteFilesError(f"SSH {action} VPS 录像文件超时") from exc
        except OSError as exc:
            raise RemoteFilesError(
                f"SSH {action} VPS 录像文件失败：{type(exc).__name__}"
            ) from exc

    def _stderr(self, proc: subprocess.CompletedProcess[bytes]) -> str:
        tail = stderr_tail(proc.stderr, lines=2)
        return redact_text(tail, secrets=self._secrets, limit=240)

    def exists(self, path: str) -> bool:
        target = self.validate_path(path)
        proc = self._run(f"test -e {shlex.quote(target)}", action="校验")
        if proc.returncode == 0:
            return True
        if proc.returncode == 1:
            return False
        detail = self._stderr(proc)
        suffix = f"：{detail}" if detail else ""
        raise RemoteFilesError(
            f"SSH 校验 VPS 录像文件失败（exit {proc.returncode}）{suffix}"
        )

    def remove(self, path: str) -> None:
        target = self.validate_path(path)
        proc = self._run(f"rm -f -- {shlex.quote(target)}", action="删除")
        if proc.returncode != 0:
            detail = self._stderr(proc)
            suffix = f"：{detail}" if detail else ""
            raise RemoteFilesError(
                f"SSH 删除 VPS 录像文件失败（exit {proc.returncode}）{suffix}"
            )
        if self.exists(target):
            raise RemoteFilesError("SSH 删除后 VPS 录像文件仍然存在")

    def existing_many(self, paths: list[str]) -> list[str]:
        """一次 SSH 调用批量检查多个录像文件是否存在（单块多片段时减少 SSH 往返）。"""
        targets = [self.validate_path(path) for path in paths]
        if not targets:
            return []
        quoted = " ".join(shlex.quote(target) for target in targets)
        command = (
            f"for p in {quoted}; do "
            "if [ -e \"$p\" ]; then printf '%s\\n' \"$p\"; fi; "
            "done; exit 0"
        )
        proc = self._run(command, action="校验")
        if proc.returncode != 0:
            detail = self._stderr(proc)
            suffix = f"：{detail}" if detail else ""
            raise RemoteFilesError(
                f"SSH 校验 VPS 录像文件失败（exit {proc.returncode}）{suffix}"
            )
        found = set(
            (proc.stdout or b"").decode("utf-8", errors="replace").splitlines()
        )
        return [target for target in targets if target in found]

    def remove_many(self, paths: list[str]) -> None:
        targets = [self.validate_path(path) for path in paths]
        if not targets:
            return
        quoted = " ".join(shlex.quote(target) for target in targets)
        proc = self._run(f"rm -f -- {quoted}", action="删除")
        if proc.returncode != 0:
            detail = self._stderr(proc)
            suffix = f"：{detail}" if detail else ""
            raise RemoteFilesError(
                f"SSH 删除 VPS 录像文件失败（exit {proc.returncode}）{suffix}"
            )
        if self.existing_many(targets):
            raise RemoteFilesError("SSH 删除后 VPS 录像文件仍然存在")
