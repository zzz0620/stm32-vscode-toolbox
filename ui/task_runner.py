"""统一的后台任务调度：显式传入 log / progress / cancel，统一管理按钮禁用、互斥、取消与异常。

设计要点：
- 任务函数签名固定为 ``fn(ctx: TaskContext) -> result``，不再用闭包反取线程对象发信号；
- 结果与异常都在 ``QThread.finished`` 之后（线程已真正退出）才在主线程回调，然后 ``deleteLater``，
  避免「QThread: Destroyed while thread is still running」；
- 同一个 key 的任务同时只允许运行一个（防止连点两次触发两次 cmake / 两次改 CMakeLists）；
- 取消通过 CancelToken 协作完成：下载分块、子进程等待、文件遍历都会检查；绝不调用 QThread.terminate()。
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import QWidget

from core.proc import CancelToken, TaskCancelled


class TaskContext:
    """传给任务函数的上下文（线程安全：log / progress 通过 Qt 信号排队到主线程）。"""

    def __init__(self, worker: "_Worker") -> None:
        self._worker = worker
        self.cancel = worker.cancel_token

    def log(self, message: str) -> None:
        self._worker.log_signal.emit(str(message))

    def progress(self, done: int, total: int, speed: str = "") -> None:
        self._worker.progress_signal.emit(done, total, speed)

    def check_cancel(self) -> None:
        self.cancel.raise_if_cancelled()


class _Worker(QThread):
    log_signal = Signal(str)
    progress_signal = Signal(object, object, str)  # 用 object 承载 >2GB 的字节数

    def __init__(self, fn: Callable[[TaskContext], Any]) -> None:
        super().__init__()
        self._fn = fn
        self.cancel_token = CancelToken()
        self.result: Any = None
        self.error: Optional[BaseException] = None
        self.error_trace = ""

    def run(self) -> None:  # noqa: D401
        try:
            self.result = self._fn(TaskContext(self))
        except BaseException as exc:  # 捕获全部异常，交给主线程统一展示
            self.error = exc
            self.error_trace = traceback.format_exc()


@dataclass
class _TaskRecord:
    key: str
    desc: str
    worker: _Worker
    widgets: list[QWidget]
    on_done: Optional[Callable[[Any], None]] = None
    on_error: Optional[Callable[[BaseException, str], None]] = None
    on_finally: Optional[Callable[[], None]] = None


def describe_exception(exc: BaseException) -> str:
    if isinstance(exc, TaskCancelled):
        return "已取消"
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


class TaskRunner(QObject):
    """后台任务调度器（只能在主线程使用）。"""

    busy_changed = Signal(list)  # 当前运行中任务描述列表
    all_finished = Signal()
    log = Signal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._tasks: dict[str, _TaskRecord] = {}
        self.accepting = True  # 关窗流程中置 False：不再接受新任务（含 on_done 里串联启动的任务）

    # ------------------------------------------------------------------
    def is_running(self, key: str) -> bool:
        return key in self._tasks

    @property
    def running_descriptions(self) -> list[str]:
        return [r.desc for r in self._tasks.values()]

    def has_running(self) -> bool:
        return bool(self._tasks)

    def start(
        self,
        key: str,
        desc: str,
        fn: Callable[[TaskContext], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException, str], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        widgets: Iterable[Optional[QWidget]] = (),
        on_finally: Optional[Callable[[], None]] = None,
    ) -> bool:
        """启动任务；同 key 任务正在运行时返回 False 并提示，不重复启动。"""
        if not self.accepting:
            return False
        if key in self._tasks:
            self.log.emit(f"[提示] 「{self._tasks[key].desc}」仍在运行，请等待完成或先取消。")
            return False

        widget_list = [w for w in widgets if w is not None]
        for w in widget_list:
            w.setEnabled(False)

        worker = _Worker(fn)
        worker.log_signal.connect(self.log)  # 信号转发：接收方 TaskRunner 在主线程，跨线程自动排队
        if on_progress is not None:
            worker.progress_signal.connect(on_progress)
        self._tasks[key] = _TaskRecord(key, desc, worker, widget_list, on_done, on_error, on_finally)
        # 连接到本对象（主线程）的槽：finished 在线程真正退出后才发出，回调一定在主线程执行
        worker.finished.connect(self._on_worker_finished)
        self.log.emit(f"开始：{desc}")
        worker.start()
        self.busy_changed.emit(self.running_descriptions)
        return True

    @Slot()
    def _on_worker_finished(self) -> None:
        worker = self.sender()
        rec = next((r for r in self._tasks.values() if r.worker is worker), None)
        if rec is None:
            return
        self._tasks.pop(rec.key, None)
        for w in rec.widgets:
            try:
                w.setEnabled(True)
            except RuntimeError:
                pass
        try:
            if rec.worker.error is None:
                self.log.emit(f"完成：{rec.desc}")
                if rec.on_done is not None:
                    rec.on_done(rec.worker.result)
            elif isinstance(rec.worker.error, TaskCancelled):
                self.log.emit(f"已取消：{rec.desc}")
            else:
                self.log.emit(f"[ERROR] {rec.desc}失败：{describe_exception(rec.worker.error)}")
                if rec.worker.error_trace:
                    self.log.emit(rec.worker.error_trace.rstrip())
                if rec.on_error is not None:
                    rec.on_error(rec.worker.error, rec.worker.error_trace)
                else:
                    from PySide6.QtWidgets import QApplication, QMessageBox

                    QMessageBox.warning(
                        QApplication.activeWindow(),
                        "执行失败",
                        f"{rec.desc}失败：\n{describe_exception(rec.worker.error)}\n\n完整错误信息见底部日志。",
                    )
        except Exception as exc:  # 回调自身出错也不能让调度器卡死
            self.log.emit(f"[ERROR] 处理「{rec.desc}」结果时出错：{describe_exception(exc)}")
            import traceback as _tb

            self.log.emit(_tb.format_exc().rstrip())
        finally:
            if rec.on_finally is not None:
                try:
                    rec.on_finally()
                except Exception:
                    pass
            rec.worker.deleteLater()
            self.busy_changed.emit(self.running_descriptions)
            if not self._tasks:
                self.all_finished.emit()

    def cancel(self, key: str) -> None:
        rec = self._tasks.get(key)
        if rec is not None:
            rec.worker.cancel_token.cancel()

    def cancel_all(self) -> None:
        for rec in list(self._tasks.values()):
            rec.worker.cancel_token.cancel()

    def wait_all(self, timeout_ms: int = 3000) -> bool:
        """阻塞等待全部线程退出（仅用于测试或进程退出前），返回是否全部结束。"""
        ok = True
        for rec in list(self._tasks.values()):
            ok = rec.worker.wait(timeout_ms) and ok
        return ok
