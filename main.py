"""STM32 VS Code + CMake 一键配置与 Keil 迁移桌面工具启动入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("STM32 VS Code Toolbox")
    win = MainWindow(auto_scan=True)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
