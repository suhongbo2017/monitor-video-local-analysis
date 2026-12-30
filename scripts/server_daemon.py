"""常驻守护进程（仅标准库）：由 start.ps1 通过 WMI 脱离终端启动。

- 单实例锁（Windows 文件锁 + 端口/健康检查），已有 8000 实例时直接退出；
- 启动 `python -m app`，stdout/stderr 追加到 logs/server.out.log / logs/server.err.log；
- 进程异常退出后 3 秒自动重启；写入 logs/daemon.pid、logs/server.pid；
- 收到 logs/daemon.stop 标记后停止子进程并退出。
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
DAEMON_PID = LOGS / "daemon.pid"
SERVER_PID = LOGS / "server.pid"
STOP_FLAG = LOGS / "daemon.stop"
LOCK_FILE = LOGS / "daemon.lock"
DAEMON_LOG = LOGS / "daemon.log"
OUT_LOG = LOGS / "server.out.log"
ERR_LOG = LOGS / "server.err.log"
MAX_LOG_BYTES = 5 * 1024 * 1024


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(DAEMON_LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def acquire_lock():
    LOGS.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK_FILE, "a+b")
    try:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def release_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        handle.close()
    except OSError:
        pass


def health_ok(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/health", timeout=1.5
        ) as response:
            return int(response.status) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def port_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def read_pid(path: Path) -> int | None:
    try:
        value = int(path.read_text(encoding="ascii", errors="ignore").strip())
        return value if value > 0 else None
    except (OSError, ValueError):
        return None


def write_pid(path: Path, pid: int) -> None:
    path.write_text(f"{pid}\n", encoding="ascii")


def rotate_log(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
            prev = path.with_name(path.name + ".prev")
            try:
                prev.unlink(missing_ok=True)
            except OSError:
                pass
            path.replace(prev)
    except OSError:
        pass


def stop_child(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    port = int(args.port)
    python_exe = str(args.python or sys.executable)
    LOGS.mkdir(parents=True, exist_ok=True)

    lock = acquire_lock()
    if lock is None:
        log("已有守护实例在运行，退出")
        return 0

    stop_requested = False
    try:
        log(f"守护启动 PID={os.getpid()} Port={port} Root={ROOT}")
        if health_ok(port) or port_listening(port):
            log(f"端口 {port} 已有实例监听，守护退出（不启动第二实例）")
            return 0
        if STOP_FLAG.exists():
            STOP_FLAG.unlink(missing_ok=True)
        write_pid(DAEMON_PID, os.getpid())
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        # 服务监听配置以项目 .env 为准，避免终端/父进程残留 APP_HOST 覆盖配置页更改；
        # 端口由 start.ps1 -Port / daemon --port 显式传入。
        env.pop("APP_HOST", None)
        env["APP_PORT"] = str(port)
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        while not STOP_FLAG.exists():
            if health_ok(port) or port_listening(port):
                log(f"端口 {port} 已被其它实例占用，等待 2 秒后重试")
                time.sleep(2)
                continue
            rotate_log(OUT_LOG)
            rotate_log(ERR_LOG)
            out_handle = open(OUT_LOG, "ab")
            err_handle = open(ERR_LOG, "ab")
            try:
                proc = subprocess.Popen(
                    [python_exe, "-m", "app"],
                    cwd=str(ROOT),
                    stdout=out_handle,
                    stderr=err_handle,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                )
            except OSError as exc:
                log(f"启动服务进程失败：{type(exc).__name__}: {exc}；3 秒后重试")
                out_handle.close()
                err_handle.close()
                time.sleep(3)
                continue
            finally:
                # 子进程已继承句柄；父进程侧关闭，避免日志文件被长期占用
                try:
                    out_handle.close()
                except OSError:
                    pass
                try:
                    err_handle.close()
                except OSError:
                    pass
            write_pid(SERVER_PID, proc.pid)
            log(f"已启动服务进程 PID={proc.pid}")
            while proc.poll() is None:
                if STOP_FLAG.exists():
                    stop_requested = True
                    break
                try:
                    proc.wait(timeout=0.7)
                except subprocess.TimeoutExpired:
                    pass
            if stop_requested or STOP_FLAG.exists():
                log("收到停止标记，停止服务进程")
                stop_child(proc)
                break
            log(f"服务进程退出 ExitCode={proc.returncode}；3 秒后自动重启")
            try:
                if read_pid(SERVER_PID) == proc.pid:
                    SERVER_PID.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(3)
    finally:
        try:
            if read_pid(SERVER_PID) is not None and read_pid(DAEMON_PID) == os.getpid():
                SERVER_PID.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            if read_pid(DAEMON_PID) == os.getpid():
                DAEMON_PID.unlink(missing_ok=True)
        except OSError:
            pass
        if stop_requested:
            try:
                STOP_FLAG.unlink(missing_ok=True)
            except OSError:
                pass
        log("守护退出")
        release_lock(lock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
