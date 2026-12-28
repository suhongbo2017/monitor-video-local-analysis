"""MiBeeNvr SSH 隧道守护：端口已监听时复用，未监听时后台建立并在断线后自动重连。

只转发本机回环 ``127.0.0.1`` 到 VPS 回环 ``127.0.0.1``，不修改 VPS 配置；
凭据/密钥来自本机现有 SSH 配置，命令行不包含密码。
"""

from __future__ import annotations

import logging
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

logger = logging.getLogger("monitor_video.tunnel")

LOOPBACK = "127.0.0.1"
DEFAULT_HOST = "47.116.199.150"
DEFAULT_USER = "root"
DEFAULT_PORT = 19090
DEFAULT_SSH_BINARY = "ssh"

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class TunnelConfigError(ValueError):
    """隧道配置非法。"""


@dataclass(frozen=True)
class TunnelConfig:
    """SSH 隧道参数；本地与远端主机固定为回环，仅端口可配置。"""

    host: str = DEFAULT_HOST
    user: str = DEFAULT_USER
    port: int = DEFAULT_PORT
    remote_port: int = DEFAULT_PORT
    ssh_binary: str = DEFAULT_SSH_BINARY
    connect_timeout_sec: int = 10
    server_alive_interval_sec: int = 15
    server_alive_count_max: int = 3
    probe_interval_sec: float = 2.0
    start_timeout_sec: float = 10.0
    backoff_base_sec: float = 1.0
    backoff_max_sec: float = 30.0

    def __post_init__(self) -> None:
        if not _SAFE_TOKEN_RE.fullmatch(self.host):
            raise TunnelConfigError("隧道主机名只能包含字母、数字、点、下划线和连字符")
        if not _SAFE_TOKEN_RE.fullmatch(self.user):
            raise TunnelConfigError("SSH 用户名只能包含字母、数字、点、下划线和连字符")
        if not (1 <= self.port <= 65535):
            raise TunnelConfigError("本地隧道端口必须在 1 到 65535 之间")
        if not (1 <= self.remote_port <= 65535):
            raise TunnelConfigError("远端回环端口必须在 1 到 65535 之间")
        if not str(self.ssh_binary).strip():
            raise TunnelConfigError("SSH 可执行文件不能为空")
        if not (1 <= self.connect_timeout_sec <= 120):
            raise TunnelConfigError("SSH ConnectTimeout 必须在 1 到 120 秒之间")
        if not (5 <= self.server_alive_interval_sec <= 300):
            raise TunnelConfigError("ServerAliveInterval 必须在 5 到 300 秒之间")
        if not (1 <= self.server_alive_count_max <= 20):
            raise TunnelConfigError("ServerAliveCountMax 必须在 1 到 20 之间")
        if not (0.01 <= self.probe_interval_sec <= 60.0):
            raise TunnelConfigError("probe_interval_sec 必须在 0.01 到 60 秒之间")
        if not (0.1 <= self.start_timeout_sec <= 120.0):
            raise TunnelConfigError("start_timeout_sec 必须在 0.1 到 120 秒之间")
        if not (0.01 <= self.backoff_base_sec <= 60.0):
            raise TunnelConfigError("backoff_base_sec 必须在 0.01 到 60 秒之间")
        if self.backoff_max_sec < self.backoff_base_sec:
            raise TunnelConfigError("backoff_max_sec 不能小于 backoff_base_sec")

    @property
    def ssh_command(self) -> list[str]:
        """生成 ssh 命令：只做本地端口转发，启用保活与转发失败即退出。"""
        return [
            str(self.ssh_binary),
            "-N",
            "-T",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            f"ServerAliveInterval={self.server_alive_interval_sec}",
            "-o",
            f"ServerAliveCountMax={self.server_alive_count_max}",
            "-o",
            f"ConnectTimeout={self.connect_timeout_sec}",
            "-o",
            "BatchMode=yes",
            "-L",
            f"{LOOPBACK}:{self.port}:{LOOPBACK}:{self.remote_port}",
            f"{self.user}@{self.host}",
        ]


def port_is_open(port: int, host: str = LOOPBACK, timeout: float = 0.5) -> bool:
    """探测本机回环端口是否已有监听（不发送业务数据）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class _Process(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def kill(self) -> None: ...


ProcessLauncher = Callable[[list[str]], Any]
PortProbe = Callable[[int], bool]


def _default_launcher(command: list[str]) -> subprocess.Popen:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(command, **kwargs)


class MiBeeNvrTunnel:
    """单守护线程管理 ssh 子进程；外部已有隧道时只复用、不接管、不终止。"""

    def __init__(
        self,
        config: TunnelConfig | None = None,
        *,
        launcher: ProcessLauncher | None = None,
        probe: PortProbe | None = None,
    ) -> None:
        self.config = config or TunnelConfig()
        self._launcher = launcher or _default_launcher
        self._probe = probe or port_is_open
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._proc: Any = None
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        """启动后台守护线程；重复调用无副作用。"""
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._run,
                name="mibeenvr-ssh-tunnel",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """停止守护线程并只清理自己启动的 ssh 子进程。"""
        with self._lock:
            thread = self._thread
            if not self._running:
                return
            self._stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    def _run(self) -> None:
        attempt = 0
        try:
            while not self._stop_event.is_set():
                if self._probe(self.config.port):
                    # 端口已监听：外部手工隧道或已有实例，直接复用，不启动第二个 ssh。
                    attempt = 0
                    self._stop_event.wait(self.config.probe_interval_sec)
                    continue

                proc = self._spawn()
                if proc is None:
                    attempt += 1
                    self._backoff(attempt)
                    continue

                self._proc = proc
                try:
                    if not self._wait_until_open(proc):
                        if not self._stop_event.is_set():
                            reason = (
                                "ssh 提前退出"
                                if proc.poll() is not None
                                else "等待本地端口监听超时"
                            )
                            logger.warning(
                                "MiBeeNvr SSH 隧道启动失败（%s），稍后重试", reason
                            )
                    else:
                        attempt = 0
                        logger.info(
                            "MiBeeNvr SSH 隧道已建立：%s:%s -> %s:%s（经 %s）",
                            LOOPBACK,
                            self.config.port,
                            LOOPBACK,
                            self.config.remote_port,
                            self.config.host,
                        )
                        while (
                            not self._stop_event.is_set()
                            and proc.poll() is None
                            and self._probe(self.config.port)
                        ):
                            self._stop_event.wait(self.config.probe_interval_sec)
                        if not self._stop_event.is_set():
                            logger.warning("MiBeeNvr SSH 隧道断开，准备重连")
                finally:
                    self._terminate(proc)
                    self._proc = None

                if self._stop_event.is_set():
                    break
                attempt += 1
                self._backoff(attempt)
        finally:
            proc = self._proc
            self._proc = None
            if proc is not None:
                self._terminate(proc)
            with self._lock:
                self._running = False
                self._thread = None

    def _spawn(self) -> Any | None:
        command = self.config.ssh_command
        logger.info("启动 MiBeeNvr SSH 隧道：%s", " ".join(command))
        try:
            return self._launcher(command)
        except OSError as exc:
            logger.warning("无法启动 ssh（%s）：%s", command[0], exc)
            return None

    def _wait_until_open(self, proc: Any) -> bool:
        deadline = time.monotonic() + self.config.start_timeout_sec
        wait_step = min(self.config.probe_interval_sec, 0.2)
        while not self._stop_event.is_set():
            if proc.poll() is not None:
                return False
            if self._probe(self.config.port):
                return True
            if time.monotonic() >= deadline:
                return False
            self._stop_event.wait(wait_step)
        return False

    def _backoff(self, attempt: int) -> None:
        delay = min(
            self.config.backoff_base_sec * (2 ** max(attempt - 1, 0)),
            self.config.backoff_max_sec,
        )
        if not self._stop_event.is_set():
            logger.info("MiBeeNvr SSH 隧道将在 %.1f 秒后重试（第 %s 次）", delay, attempt)
            self._stop_event.wait(delay)

    @staticmethod
    def _terminate(proc: Any) -> None:
        if proc is None:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                return
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass


def main() -> int:
    """自检入口：``python -m app.tunnel`` 检查本地 19090 是否已监听。"""
    from .config import Settings

    settings = Settings.from_env()
    port = settings.mibeenvr_tunnel_local_port
    if port_is_open(port):
        print(f"MiBeeNvr 隧道端口 {LOOPBACK}:{port} 已监听")
        return 0
    print(
        f"MiBeeNvr 隧道端口 {LOOPBACK}:{port} 未监听"
        + (
            "（应用启动时会自动建立 SSH 隧道）"
            if settings.mibeenvr_tunnel_enabled
            else "（自动隧道已关闭，请手动建立 SSH 隧道）"
        )
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
