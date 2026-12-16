"""STM32 VS Code + CMake 一键配置与 Keil 迁移桌面工具启动入口。"""

from __future__ import annotations

import sys
import traceback
from datetime import datetime

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from core.paths import app_home, logs_dir


def _install_excepthook() -> None:
    """未捕获异常写入日志文件并弹窗提示（打包后无控制台，否则异常会被静默吞掉）。"""

    def _hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log_file = logs_dir() / "crash.log"
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as fp:
                fp.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{text}")
        except OSError:
            pass
        sys.__stderr__ and sys.__stderr__.write(text)
        if QApplication.instance() is not None:
            QMessageBox.critical(
                None,
                "程序内部错误",
                f"{exc_type.__name__}: {exc}\n\n完整错误已写入：\n{log_file}\n\n程序可以继续使用；如问题反复出现请附上该文件反馈。",
            )

    sys.excepthook = _hook


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("STM32 VS Code Toolbox")
    _install_excepthook()

    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(home / "instance.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, "已在运行", "STM32 VS Code 工具箱已经打开了一个窗口，请切换到该窗口使用。")
        return 0

    from ui.main_window import MainWindow

    win = MainWindow(auto_scan=True)
    win.show()
    code = app.exec()
    lock.unlock()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
