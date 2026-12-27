"""STM32 VS Code + CMake 工具箱主窗口：左侧 6 栏导航 + 右侧页面 + 底部可折叠实时日志。

页面实现位于 ui/pages/，共享状态在 ui/app_state.AppState，后台任务由 ui/task_runner.TaskRunner 统一调度。
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core import __version__
from core.backup import BackupManager
from core.paths import backups_dir
from ui.app_state import AppState
from ui.common import APP_STYLESHEET, AppContext, indicator_stylesheet
from ui.pages.backup_page import BackupPage
from ui.pages.downloader_page import DownloaderPage
from ui.pages.env_page import EnvPage
from ui.pages.extensions_page import ExtensionsPage
from ui.pages.project_page import ProjectPage
from ui.pages.vscode_config_page import VSCodeConfigPage
from ui.task_runner import TaskRunner

NAV_TITLES = ["环境与硬件体检", "VS Code 插件管理", "工具链与离线包", "体感配置与预设", "工程与 Keil 迁移", "备份回滚与日志"]


def program_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


class MainWindow(QMainWindow):
    def __init__(self, auto_scan: bool = True, backup_root: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"STM32 VS Code + CMake 工具箱 v{__version__}")
        self.app_dir = program_dir()
        # 备份统一放在 %LOCALAPPDATA%\STM32_VSCode_Toolbox\backups，不随程序目录（dist/）分发；
        # 旧版本放在程序目录 backups/ 下的快照仍然可以在备份页查看与还原。
        self.backup_mgr = BackupManager(backup_root or backups_dir(), legacy_roots=[self.app_dir / "backups"])
        self._closing = False

        self.state = AppState(self)
        self.runner = TaskRunner(self)
        self.ctx = AppContext(self.state, self.runner, self.backup_mgr, self.append_log, self.app_dir)

        self._build_ui()
        self.setStyleSheet(APP_STYLESHEET + indicator_stylesheet())
        self._fit_to_screen()
        self.runner.log.connect(self.append_log)
        self.runner.busy_changed.connect(self._on_busy_changed)
        self.runner.all_finished.connect(self._maybe_close)
        self.append_log(f"工具箱就绪（程序目录：{self.app_dir}，备份目录：{self.backup_mgr.backup_root}）")
        self.page_backup.refresh()
        if auto_scan:
            QTimer.singleShot(0, self.page_env.run_env_scan)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(splitter)

        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("NavList")
        self.nav.setMinimumWidth(150)
        self.nav.setMaximumWidth(200)
        for t in NAV_TITLES:
            self.nav.addItem(QListWidgetItem(t))
        tl.addWidget(self.nav)

        self.page_env = EnvPage(self.ctx)
        self.page_ext = ExtensionsPage(self.ctx)
        self.page_dl = DownloaderPage(self.ctx)
        self.page_cfg = VSCodeConfigPage(self.ctx)
        self.page_proj = ProjectPage(self.ctx)
        self.page_backup = BackupPage(self.ctx)
        self.pages = QStackedWidget()
        for p in (self.page_env, self.page_ext, self.page_dl, self.page_cfg, self.page_proj, self.page_backup):
            self.pages.addWidget(p)
        tl.addWidget(self.pages, stretch=1)
        self.nav.currentRowChanged.connect(self._on_nav)
        splitter.addWidget(top)

        self.log_box = QWidget()
        ll = QVBoxLayout(self.log_box)
        ll.setContentsMargins(8, 4, 8, 6)
        ll.setSpacing(4)
        bar = QHBoxLayout()
        title = QLabel("实时日志")
        title.setStyleSheet("font-weight: 600;")
        self.lbl_busy = QLabel("空闲")
        self.lbl_busy.setStyleSheet("color: #57606A;")
        self.btn_cancel_all = QPushButton("取消全部任务")
        self.btn_cancel_all.setEnabled(False)
        self.btn_cancel_all.clicked.connect(self.runner.cancel_all)
        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(lambda: self.log_view.clear())
        self.btn_toggle = QPushButton("折叠日志")
        self.btn_toggle.clicked.connect(self._toggle_log)
        bar.addWidget(title)
        bar.addSpacing(12)
        bar.addWidget(self.lbl_busy, stretch=1)
        bar.addWidget(self.btn_cancel_all)
        bar.addWidget(btn_clear)
        bar.addWidget(self.btn_toggle)
        ll.addLayout(bar)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        ll.addWidget(self.log_view)
        splitter.addWidget(self.log_box)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        self._splitter = splitter
        self._log_collapsed = False
        self.nav.setCurrentRow(0)

    def _fit_to_screen(self) -> None:
        """按可用屏幕区域设置初始尺寸（1366×768 @125% 等小屏也能完整放下）。"""
        self.setMinimumSize(760, 520)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1180, 780)
            return
        avail = screen.availableGeometry()
        w = min(1180, int(avail.width() * 0.92))
        h = min(800, int(avail.height() * 0.9))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)
        self._splitter.setSizes([int(h * 0.78), int(h * 0.22)])

    def _on_nav(self, idx: int) -> None:
        self.pages.setCurrentIndex(idx)
        page = self.pages.widget(idx)
        hook = getattr(page, "on_show", None)
        if callable(hook):
            hook()

    def _toggle_log(self) -> None:
        self._log_collapsed = not self._log_collapsed
        self.log_view.setVisible(not self._log_collapsed)
        self.btn_toggle.setText("展开日志" if self._log_collapsed else "折叠日志")
        self.log_box.setMaximumHeight(40 if self._log_collapsed else 16777215)

    def append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{ts}] {message}")

    def _on_busy_changed(self, descs: list) -> None:
        self.btn_cancel_all.setEnabled(bool(descs))
        self.lbl_busy.setText("正在执行：" + "、".join(descs) if descs else ("正在等待后台任务结束后关闭..." if self._closing else "空闲"))

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # type: ignore[override]
        if not self.runner.has_running():
            event.accept()
            return
        if not self._closing:
            names = "\n".join(f"- {d}" for d in self.runner.running_descriptions)
            reply = QMessageBox.question(
                self,
                "后台任务正在运行",
                f"以下任务尚未结束：\n{names}\n\n选择「是」将请求取消这些任务（会结束 openocd / cmake 等子进程，"
                "已下载到一半的文件会被丢弃，正在写入的配置文件仍会完整写完），全部停止后自动关闭窗口。\n选择「否」继续运行。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._closing = True
            self.runner.accepting = False
            self.runner.cancel_all()
            self._on_busy_changed(self.runner.running_descriptions)
            event.ignore()
            return
        # 已请求取消但仍有任务没停下（例如卡在不可中断的系统调用里）：再次关窗时允许强制退出
        names = "\n".join(f"- {d}" for d in self.runner.running_descriptions)
        reply = QMessageBox.warning(
            self,
            "任务仍未停止",
            f"以下任务还在收尾：\n{names}\n\n选择「是」立即退出程序（正在写入的文件可能不完整，可在下次启动后到备份页还原）；"
            "选择「否」继续等待。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            import os

            os._exit(1)
        event.ignore()

    def _maybe_close(self) -> None:
        if self._closing:
            self.close()


__all__ = ["MainWindow"]
