"""界面层离屏测试：TaskRunner 互斥 / 取消 / 异常回传，以及主窗口全部页面可构建（不触发任何写盘操作）。"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("STM32_TOOLBOX_HOME", tempfile.mkdtemp(prefix="tbx_ui_home_"))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from core.proc import TaskCancelled  # noqa: E402
from ui.task_runner import TaskRunner  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv)


def _wait(runner: TaskRunner, timeout_ms: int = 10000) -> None:
    if not runner.has_running():
        return
    loop = QEventLoop()
    runner.all_finished.connect(loop.quit)
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()


class TestTaskRunner(unittest.TestCase):
    def test_result_dedup_and_widgets(self) -> None:
        runner = TaskRunner()
        btn = QPushButton()
        results, logs = [], []
        runner.log.connect(logs.append)

        def slow(ctx):
            ctx.log("working")
            for _ in range(20):
                ctx.check_cancel()
                time.sleep(0.02)
            return 42

        self.assertTrue(runner.start("k", "任务A", slow, results.append, widgets=[btn]))
        self.assertFalse(btn.isEnabled())
        self.assertFalse(runner.start("k", "任务A", slow, results.append))
        _wait(runner)
        self.assertEqual(results, [42])
        self.assertTrue(btn.isEnabled())
        self.assertIn("working", logs)

    def test_error_and_cancel(self) -> None:
        runner = TaskRunner()
        errors, done = [], []

        def boom(_ctx):
            raise KeyError("x")

        runner.start("e", "出错任务", boom, done.append, on_error=lambda e, t: errors.append((e, t)))
        _wait(runner)
        self.assertEqual(done, [])
        self.assertIsInstance(errors[0][0], KeyError)
        self.assertIn("Traceback", errors[0][1])

        def long(ctx):
            while True:
                ctx.check_cancel()
                time.sleep(0.01)

        cancelled = []
        runner.start("c", "长任务", long, done.append, on_error=lambda e, t: cancelled.append(e))
        QTimer.singleShot(100, runner.cancel_all)
        _wait(runner)
        self.assertEqual(done, [])
        self.assertEqual(cancelled, [])  # 取消不算错误，不弹窗
        self.assertFalse(runner.has_running())
        _ = TaskCancelled


class TestMainWindowSmoke(unittest.TestCase):
    def test_build_all_pages(self) -> None:
        from ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as td:
            w = MainWindow(auto_scan=False, backup_root=os.path.join(td, "b"))
            w.show()
            for i in range(w.nav.count()):
                w.nav.setCurrentRow(i)
                _APP.processEvents()
            _wait(w.runner)
            self.assertGreaterEqual(w.minimumSize().width(), 700)
            self.assertLessEqual(w.minimumSize().width(), 800)
            log = w.log_view.toPlainText()
            self.assertNotIn("[ERROR]", log)
            # 共享状态：「VS Code 设置」页的路径修改会同步给其它页面
            w.state.update_paths(openocd=r"X:\openocd\bin\openocd.exe")
            _APP.processEvents()
            self.assertEqual(w.page_debug.flash.ed_ocd.text(), r"X:\openocd\bin\openocd.exe")
            self.assertEqual(w.page_cfg.path_edits["openocd"].text(), r"X:\openocd\bin\openocd.exe")
            w.close()
            _wait(w.runner)

    def test_buttons_not_clipped(self) -> None:
        """回归：FlowLayout 首次布局时跳过了"尚未显示"的按钮，按钮停在默认 640x480 几何上被父容器裁掉。"""
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QTabWidget

        from ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as td:
            w = MainWindow(auto_scan=False, backup_root=os.path.join(td, "b"))
            w.resize(1280, 800)
            w.show()
            clipped: list[str] = []

            def check(tag: str) -> None:
                for b in w.findChildren(QPushButton):
                    par = b.parentWidget()
                    if par is None or not b.isVisible():
                        continue
                    if not QRect(0, 0, par.width(), par.height()).contains(b.geometry()):
                        clipped.append(f"{tag}: {b.text()} {b.geometry()} in {par.size()}")

            for i in range(w.nav.count()):
                w.nav.setCurrentRow(i)
                _APP.processEvents()
                tabs = w.pages.currentWidget().findChildren(QTabWidget)
                if tabs:
                    for t in tabs:
                        for j in range(t.count()):
                            t.setCurrentIndex(j)
                            _APP.processEvents()
                            check(f"page{i}/{t.tabText(j)}")
                else:
                    check(f"page{i}")
            self.assertEqual(clipped, [])
            w.close()
            _wait(w.runner)


if __name__ == "__main__":
    unittest.main(verbosity=2)
