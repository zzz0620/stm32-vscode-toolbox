"""可取消、可超时、不弹黑框的子进程执行与任务取消令牌。"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional, Sequence

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class TaskCancelled(Exception):
    """任务被用户取消。"""


class CancelToken:
    """线程安全的取消标记，由界面层置位、业务层在循环与子进程等待中轮询。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise TaskCancelled("任务已取消")


def check_cancel(cancel: Optional[CancelToken]) -> None:
    if cancel is not None:
        cancel.raise_if_cancelled()


@dataclass
class ProcResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def combined(self) -> str:
        return "\n".join(x for x in (self.stdout.strip(), self.stderr.strip()) if x).strip()


def _kill_tree(proc: subprocess.Popen) -> None:
    """结束进程及其子进程（cmake → ninja → gcc 这类进程树）。"""
    if proc.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def kill_process_tree(proc: subprocess.Popen) -> None:
    """结束子进程及其全部子进程（Windows 用 taskkill /T）。"""
    if proc.poll() is None:
        _kill_tree(proc)


def run_process(
    cmd: Sequence[str],
    timeout: Optional[float] = None,
    cancel: Optional[CancelToken] = None,
    cwd: Optional[str] = None,
    env: Optional[dict[str, str]] = None,
    poll_interval: float = 0.25,
) -> ProcResult:
    """执行子进程；超时返回 returncode=-1，启动失败返回 -2，取消时结束进程树并抛出 TaskCancelled。"""
    check_cancel(cancel)
    try:
        proc = subprocess.Popen(
            list(cmd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
    except OSError as exc:
        return ProcResult(-2, "", str(exc))

    deadline = (time.monotonic() + timeout) if timeout else None
    while True:
        try:
            out, err = proc.communicate(timeout=poll_interval)
            return ProcResult(proc.returncode, out or "", err or "")
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.cancelled:
                _kill_tree(proc)
                proc.communicate()
                raise TaskCancelled("任务已取消（已结束子进程）")
            if deadline is not None and time.monotonic() > deadline:
                _kill_tree(proc)
                out, err = proc.communicate()
                return ProcResult(-1, out or "", (err or "") + f"\n执行超时（>{timeout}s）", timed_out=True)
