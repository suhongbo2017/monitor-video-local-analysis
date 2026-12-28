from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.main import create_app
from app.tunnel import (
    MiBeeNvrTunnel,
    TunnelConfig,
    TunnelConfigError,
    port_is_open,
)
from conftest import build_settings


class DummyListener:
    """模拟已监听的本地转发端口：后台 accept 并立即关闭，避免探测连接占满 backlog。"""

    def __init__(self, port: int = 0) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", port))
        self._sock.listen(16)
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("等待条件超时")


class FakeProcess:
    """最小 Popen 替身：支持 poll/terminate/kill/wait。"""

    def __init__(
        self,
        *,
        returncode: int | None = None,
        on_terminate: Callable[[], None] | None = None,
    ) -> None:
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self._on_terminate = on_terminate
        self._done = threading.Event()
        if returncode is not None:
            self._done.set()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        if self.returncode is None:
            self.terminated = True
            self.returncode = 0
            self._done.set()
        if self._on_terminate is not None:
            self._on_terminate()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._done.set()

    def wait(self, timeout: float | None = None) -> int:
        self._done.wait(timeout)
        return self.returncode if self.returncode is not None else -1


def test_ssh_command_contains_required_options_and_loopback_only():
    config = TunnelConfig(host="vps.example", user="ops", port=19091)
    command = config.ssh_command

    assert command[0] == "ssh"
    assert "-N" in command
    assert "ExitOnForwardFailure=yes" in command
    assert f"ServerAliveInterval={config.server_alive_interval_sec}" in command
    assert f"ServerAliveCountMax={config.server_alive_count_max}" in command
    assert "BatchMode=yes" in command
    assert "127.0.0.1:19091:127.0.0.1:19090" in command
    assert command[-1] == "ops@vps.example"
    joined = " ".join(command).lower()
    assert "password" not in joined
    assert "-pw" not in joined
    # 只允许回环绑定，命令中不出现 0.0.0.0 或 *: 转发
    assert "0.0.0.0" not in joined
    assert "-g" not in command


def test_tunnel_config_validation_and_settings_defaults(tmp_path: Path):
    with pytest.raises(TunnelConfigError):
        TunnelConfig(host="-oProxyCommand=evil")
    with pytest.raises(TunnelConfigError):
        TunnelConfig(user="root@evil")
    with pytest.raises(TunnelConfigError):
        TunnelConfig(port=70000)
    with pytest.raises(TunnelConfigError):
        TunnelConfig(remote_port=0)
    with pytest.raises(TunnelConfigError):
        TunnelConfig(ssh_binary="  ")

    defaults = build_settings(tmp_path, MIBEENVR_TUNNEL_ENABLED=True)
    assert defaults.mibeenvr_tunnel_host == "47.116.199.150"
    assert defaults.mibeenvr_tunnel_user == "root"
    assert defaults.mibeenvr_tunnel_local_port == 19090
    assert defaults.mibeenvr_tunnel_remote_port == 19090
    assert defaults.mibeenvr_tunnel_ssh_binary == "ssh"

    custom = build_settings(
        tmp_path,
        MIBEENVR_TUNNEL_ENABLED=False,
        MIBEENVR_TUNNEL_HOST="10.0.0.5",
        MIBEENVR_TUNNEL_USER="ops",
        MIBEENVR_TUNNEL_LOCAL_PORT=19091,
        MIBEENVR_TUNNEL_REMOTE_PORT=19092,
        MIBEENVR_TUNNEL_SSH_BINARY="/opt/ssh",
    )
    assert custom.mibeenvr_tunnel_enabled is False
    assert custom.mibeenvr_tunnel_host == "10.0.0.5"
    assert custom.mibeenvr_tunnel_user == "ops"
    assert custom.mibeenvr_tunnel_local_port == 19091
    assert custom.mibeenvr_tunnel_remote_port == 19092
    assert custom.mibeenvr_tunnel_ssh_binary == "/opt/ssh"

    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_TUNNEL_HOST="-bad host")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_TUNNEL_USER="bad user")
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_TUNNEL_LOCAL_PORT=0)
    with pytest.raises(ConfigError):
        build_settings(tmp_path, MIBEENVR_TUNNEL_REMOTE_PORT=70000)


def test_reuses_existing_listener_without_launching_ssh():
    listener = DummyListener()
    port = listener.port
    calls: list[list[str]] = []

    def launcher(command: list[str]) -> Any:
        calls.append(command)
        raise AssertionError("端口已监听时不应启动 ssh")

    tunnel = MiBeeNvrTunnel(
        TunnelConfig(port=port, probe_interval_sec=0.02),
        launcher=launcher,
        probe=lambda p: port_is_open(p, timeout=0.2),
    )
    try:
        tunnel.start()
        time.sleep(0.15)
        assert calls == []
        assert tunnel.running is True
        tunnel.stop()
        assert tunnel.running is False
        # 外部监听器不受影响
        assert port_is_open(port, timeout=0.2)
    finally:
        tunnel.stop()
        listener.close()


def test_starts_ssh_with_required_options_when_port_closed():
    port = _free_port()
    calls: list[list[str]] = []
    procs: list[FakeProcess] = []
    sockets: list[DummyListener] = []

    def launcher(command: list[str]) -> FakeProcess:
        calls.append(command)
        sock = DummyListener(port)
        sockets.append(sock)
        proc = FakeProcess(on_terminate=sock.close)
        procs.append(proc)
        return proc

    tunnel = MiBeeNvrTunnel(
        TunnelConfig(
            port=port,
            probe_interval_sec=0.02,
            start_timeout_sec=1.0,
        ),
        launcher=launcher,
    )
    try:
        tunnel.start()
        _wait_until(lambda: port_is_open(port, timeout=0.1))
        assert len(calls) == 1
        command = calls[0]
        assert "ExitOnForwardFailure=yes" in command
        assert any(arg.startswith("ServerAliveInterval=") for arg in command)
        assert any(arg.startswith("ServerAliveCountMax=") for arg in command)
        assert f"127.0.0.1:{port}:127.0.0.1:19090" in command
        assert command[-1] == "root@47.116.199.150"
        tunnel.stop()
        assert procs[0].terminated is True
        assert port_is_open(port, timeout=0.1) is False
    finally:
        tunnel.stop()
        for sock in sockets:
            sock.close()


def test_retries_failed_ssh_with_backoff_then_connects():
    port = _free_port()
    calls: list[list[str]] = []
    started_at: list[float] = []
    sockets: list[DummyListener] = []
    procs: list[FakeProcess] = []

    def launcher(command: list[str]) -> FakeProcess:
        calls.append(command)
        started_at.append(time.monotonic())
        if len(calls) == 1:
            proc = FakeProcess(returncode=1)  # 模拟 ssh 立即失败
            procs.append(proc)
            return proc
        sock = DummyListener(port)
        sockets.append(sock)
        proc = FakeProcess(on_terminate=sock.close)
        procs.append(proc)
        return proc

    tunnel = MiBeeNvrTunnel(
        TunnelConfig(
            port=port,
            probe_interval_sec=0.02,
            start_timeout_sec=0.5,
            backoff_base_sec=0.15,
            backoff_max_sec=0.4,
        ),
        launcher=launcher,
    )
    try:
        tunnel.start()
        _wait_until(lambda: port_is_open(port, timeout=0.1))
        assert len(calls) == 2
        assert started_at[1] - started_at[0] >= 0.12
        assert tunnel.running is True
    finally:
        tunnel.stop()
        for sock in sockets:
            sock.close()


def test_restarts_own_tunnel_when_port_disappears():
    port = _free_port()
    calls: list[list[str]] = []
    sockets: list[DummyListener] = []
    procs: list[FakeProcess] = []

    def launcher(command: list[str]) -> FakeProcess:
        calls.append(command)
        sock = DummyListener(port)
        sockets.append(sock)
        proc = FakeProcess(on_terminate=sock.close)
        procs.append(proc)
        return proc

    tunnel = MiBeeNvrTunnel(
        TunnelConfig(
            port=port,
            probe_interval_sec=0.03,
            start_timeout_sec=1.0,
            backoff_base_sec=0.02,
            backoff_max_sec=0.05,
        ),
        launcher=launcher,
    )
    try:
        tunnel.start()
        _wait_until(lambda: port_is_open(port, timeout=0.1))
        assert len(calls) == 1

        sockets[0].close()  # ssh 进程仍在但转发端口已不可达
        _wait_until(lambda: len(calls) >= 2 and port_is_open(port, timeout=0.1))
        assert procs[0].terminated is True
        assert len(sockets) >= 2
    finally:
        tunnel.stop()
        for sock in sockets:
            sock.close()


def test_stop_is_idempotent_and_safe_without_start():
    port = _free_port()
    tunnel = MiBeeNvrTunnel(TunnelConfig(port=port))
    tunnel.stop()
    tunnel.stop()
    assert tunnel.running is False


def test_app_startup_reuses_existing_tunnel(tmp_path: Path):
    listener = DummyListener()
    port = listener.port
    try:
        settings = build_settings(
            tmp_path,
            MIBEENVR_TUNNEL_ENABLED=True,
            MIBEENVR_TUNNEL_LOCAL_PORT=port,
        )
        app = create_app(settings)
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            assert app.state.tunnel is not None
            assert app.state.tunnel.running is True
        assert app.state.tunnel.running is False
        assert port_is_open(port, timeout=0.2) is True
    finally:
        listener.close()
