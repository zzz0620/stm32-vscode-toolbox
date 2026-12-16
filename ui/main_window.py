"""STM32 VS Code + CMake 一键配置与 Keil 迁移桌面工具（PySide6 极简工程灰白风主界面）。"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import __version__
from core.backup import BackupManager
from core.downloader import (
    KEIL_PACK_CATEGORIES,
    KEIL_PACK_REPOS,
    SVD_CATALOG,
    TOOLCHAIN_CATALOG,
    download_and_install_keil_pack,
    download_and_install_tool,
    download_svd_file,
    install_keil_pack_to_keil,
    prepend_dirs_to_user_path,
    set_user_path_via_dotnet,
)
from core.env_scanner import (
    EnvironmentReport,
    HandshakeResult,
    KeilInstallation,
    compute_readiness_summary,
    default_tools_root,
    detect_keil_installations,
    generate_newcomer_acceptance_report,
    inspect_keil_directory,
    list_installed_keil_packs,
    list_local_svd_files,
    scan_environment,
    test_openocd_handshake,
)
from core.extensions import (
    RECOMMENDED_BUNDLE,
    ExtensionItem,
    clean_orphan_dirs,
    compute_extensions_summary,
    install_extensions,
    scan_extensions,
    uninstall_extensions,
)
from core.hpm_support import (
    HPM_CHIP_CATALOG,
    HPM_PROBES,
    HpmSdkInstallation,
    SesInstallation,
    detect_hpm_sdks,
    detect_ses_installations,
    generate_hpm_vscode_project_config,
    generate_ses_clangd_and_compile_commands,
    generate_ses_vscode_tasks_and_launch,
    inspect_hpm_sdk_dir,
)
from core.project_migrator import (
    ElfMemoryReport,
    FirmwareOpResult,
    KeilGccCompatReport,
    ProjectHealthItem,
    ProjectVerifyResult,
    UvprojxInfo,
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    build_cmsis_dsp_gcc_static_lib,
    configure_shared_lib_clangd,
    detect_freertos_and_rtt,
    detect_project_name_and_chip,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_clangd_for_keil_mode_a,
    generate_stm32_workspace_settings,
    generate_vscode_tasks_and_launch,
    guess_mcpu,
    guess_openocd_target,
    inject_cmake_lists,
    inspect_h7_linker_script,
    inspect_project_health,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    patch_h7_linker_script,
    read_shared_lib_clangd_target,
    run_openocd_firmware_op,
    scan_keil_gcc_compatibility,
    scan_user_sources,
    verify_project_build_and_clangd,
)
from core.vscode_config import (
    SETTINGS_OPTION_META,
    SettingsOptions,
    TeamPreset,
    ToolchainPathHints,
    apply_keil_keybindings,
    apply_vscode_settings,
    export_team_preset,
    import_team_preset,
    inspect_keybindings_status,
    inspect_settings_status,
    preview_settings_changes,
)

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #FFFFFF;
    color: #1F2328;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 9pt;
}
QListWidget#NavList {
    background-color: #F6F7F9;
    border: none;
    border-right: 1px solid #D0D7DE;
    outline: none;
    padding-top: 6px;
}
QListWidget#NavList::item {
    padding: 11px 16px;
    border-left: 3px solid transparent;
    color: #24292F;
}
QListWidget#NavList::item:hover {
    background-color: #EAEEF2;
}
QListWidget#NavList::item:selected {
    background-color: #FFFFFF;
    color: #0969DA;
    font-weight: 600;
    border-left: 3px solid #0969DA;
}
QGroupBox {
    font-weight: 600;
    border: 1px solid #D0D7DE;
    border-radius: 4px;
    margin-top: 10px;
    padding: 10px;
    background-color: #FFFFFF;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #1F2328;
}
QPushButton {
    background-color: #F6F8FA;
    border: 1px solid #D0D7DE;
    border-radius: 4px;
    padding: 5px 12px;
    color: #24292F;
}
QPushButton:hover {
    background-color: #EEF1F4;
    border-color: #AFB8C1;
}
QPushButton:pressed {
    background-color: #E2E6EA;
}
QPushButton:disabled {
    color: #8C959F;
    background-color: #F6F8FA;
}
QPushButton#PrimaryBtn {
    background-color: #0969DA;
    border: 1px solid #0969DA;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #0860CA;
}
QPushButton#DangerBtn {
    background-color: #FFFFFF;
    border: 1px solid #CF222E;
    color: #CF222E;
}
QPushButton#DangerBtn:hover {
    background-color: #FFEBE9;
}
QLineEdit, QComboBox, QPlainTextEdit {
    border: 1px solid #D0D7DE;
    border-radius: 4px;
    padding: 4px 6px;
    background-color: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {
    border-color: #0969DA;
}
QTableWidget {
    border: 1px solid #D0D7DE;
    gridline-color: #EAEEF2;
    selection-background-color: #DDF4FF;
    selection-color: #1F2328;
    alternate-background-color: #FAFBFD;
}
QHeaderView::section {
    background-color: #F6F8FA;
    border: none;
    border-right: 1px solid #D0D7DE;
    border-bottom: 1px solid #D0D7DE;
    padding: 5px 8px;
    font-weight: 600;
    color: #24292F;
}
QTabWidget::pane {
    border: 1px solid #D0D7DE;
    border-radius: 4px;
    top: -1px;
}
QTabBar::tab {
    background-color: #F6F8FA;
    border: 1px solid #D0D7DE;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    border-bottom-color: #FFFFFF;
    color: #0969DA;
    font-weight: 600;
}
QProgressBar {
    border: 1px solid #D0D7DE;
    border-radius: 4px;
    text-align: center;
    background-color: #F6F8FA;
    height: 18px;
}
QProgressBar::chunk {
    background-color: #0969DA;
}
QPlainTextEdit#LogView {
    background-color: #FAFBFD;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 8.5pt;
    border: 1px solid #D0D7DE;
}
"""


class DropLineEdit(QLineEdit):
    """支持拖拽本地文件/目录填充路径的输入框。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # type: ignore[override]
        urls = event.mimeData().urls()
        if urls:
            local = urls[0].toLocalFile()
            if local:
                self.setText(local)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class WorkerThread(QThread):
    """通用后台任务线程，避免扫描/下载/OpenOCD/卸载阻塞主界面。"""

    log_signal = Signal(str)
    progress_signal = Signal(int, int, str)
    done_signal = Signal(object)
    error_signal = Signal(str)

    def __init__(
        self,
        fn: Callable[..., Any],
        pass_emitters: bool = False,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self._fn = fn
        self._pass_emitters = pass_emitters
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            if self._pass_emitters:
                result = self._fn(self.log_signal.emit, self.progress_signal.emit)
            else:
                result = self._fn(*self._args, **self._kwargs)
            self.done_signal.emit(result)
        except Exception as exc:
            self.error_signal.emit(str(exc))


def _set_status_item(item: QTableWidgetItem, status: str) -> None:
    colors = {
        "ok": QColor("#1A7F37"),
        "recommended": QColor("#1A7F37"),
        "warning": QColor("#9A6700"),
        "redundant": QColor("#9A6700"),
        "orphan": QColor("#BC4C00"),
        "conflict": QColor("#CF222E"),
        "missing": QColor("#CF222E"),
        "HIGH": QColor("#CF222E"),
        "INFO": QColor("#0969DA"),
    }
    if status in colors:
        item.setForeground(colors[status])
        font = item.font()
        font.setBold(True)
        item.setFont(font)


class MainWindow(QMainWindow):
    """STM32 VS Code Toolbox 主窗口（6 栏纯文字导航 + 底部可折叠实时日志）。"""

    def __init__(self, auto_scan: bool = True) -> None:
        super().__init__()
        self.setWindowTitle(f"STM32 VS Code + CMake 工具箱 v{__version__}")
        self.resize(1180, 780)
        self.setMinimumSize(980, 660)

        # 确定备份目录（优先程序所在目录 backups/；若程序位于只读目录则自动回退 LOCALAPPDATA）
        if getattr(sys, "frozen", False):
            self.app_dir = Path(sys.executable).resolve().parent
        else:
            self.app_dir = Path(__file__).resolve().parent.parent
        backup_fallback_note = ""
        try:
            self.backup_mgr = BackupManager(self.app_dir / "backups")
        except OSError:
            local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
            fallback_dir = local_appdata / "STM32_VSCode_Toolbox" / "backups"
            self.backup_mgr = BackupManager(fallback_dir)
            backup_fallback_note = f"（程序目录不可写，备份已自动切换至 {fallback_dir}）"

        self._default_tools_root = default_tools_root()
        self.env_report: Optional[EnvironmentReport] = None
        self.keil_installations: list[KeilInstallation] = []
        self.hpm_sdks: list[HpmSdkInstallation] = []
        self.ext_items: list[ExtensionItem] = []
        self.parsed_uvprojx: Optional[UvprojxInfo] = None
        self.installed_tool_bins: dict[str, str] = {}
        self._workers: list[WorkerThread] = []

        self._build_ui()
        self.setStyleSheet(APP_STYLESHEET)
        self._refresh_snapshots_table()
        self.append_log(
            f"工具箱就绪（工作目录：{self.app_dir}，备份目录：{self.backup_mgr.backup_root}）{backup_fallback_note}"
        )

        if auto_scan:
            self.run_env_scan()

    # ------------------------------------------------------------------
    # 布局骨架
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Vertical)
        root_layout.addWidget(splitter)

        # 上半区：左侧 6 栏导航 + 右侧页面堆叠
        top_widget = QWidget()
        top_layout = QHBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(0)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("NavList")
        self.nav_list.setFixedWidth(185)
        nav_titles = [
            "环境与硬件体检",
            "VS Code 插件管理",
            "工具链与离线包",
            "体感配置与预设",
            "工程与 Keil 迁移",
            "备份回滚与日志",
        ]
        for title in nav_titles:
            self.nav_list.addItem(QListWidgetItem(title))
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        top_layout.addWidget(self.nav_list)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_page_env())
        self.pages.addWidget(self._build_page_extensions())
        self.pages.addWidget(self._build_page_downloader())
        self.pages.addWidget(self._build_page_vscode_config())
        self.pages.addWidget(self._build_page_project())
        self.pages.addWidget(self._build_page_backup())
        top_layout.addWidget(self.pages, stretch=1)

        splitter.addWidget(top_widget)

        # 底部常驻可折叠纯文本实时日志区
        self.log_container = QWidget()
        log_layout = QVBoxLayout(self.log_container)
        log_layout.setContentsMargins(8, 4, 8, 6)
        log_layout.setSpacing(4)

        log_bar = QHBoxLayout()
        self.lbl_log_title = QLabel("实时日志")
        self.lbl_log_title.setStyleSheet("font-weight: 600; color: #24292F;")
        self.lbl_busy_status = QLabel("空闲")
        self.lbl_busy_status.setStyleSheet("color: #57606A;")
        self.btn_toggle_log = QPushButton("折叠日志")
        self.btn_toggle_log.setFixedHeight(24)
        self.btn_toggle_log.clicked.connect(self._toggle_log_panel)
        self.btn_clear_log = QPushButton("清空")
        self.btn_clear_log.setFixedHeight(24)
        self.btn_clear_log.clicked.connect(lambda: self.log_view.clear())

        log_bar.addWidget(self.lbl_log_title)
        log_bar.addSpacing(12)
        log_bar.addWidget(self.lbl_busy_status, stretch=1)
        log_bar.addWidget(self.btn_clear_log)
        log_bar.addWidget(self.btn_toggle_log)
        log_layout.addLayout(log_bar)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        log_layout.addWidget(self.log_view)

        splitter.addWidget(self.log_container)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([610, 150])
        self._main_splitter = splitter
        self._log_collapsed = False

        self.nav_list.setCurrentRow(0)

    def _on_nav_changed(self, idx: int) -> None:
        self.pages.setCurrentIndex(idx)
        if idx == 2:
            self._refresh_local_svd_inventory()
        elif idx == 3:
            self._refresh_vscode_config_preview()
        elif idx == 5:
            self._refresh_snapshots_table()

    def _toggle_log_panel(self) -> None:
        self._log_collapsed = not self._log_collapsed
        self.log_view.setVisible(not self._log_collapsed)
        self.btn_toggle_log.setText("展开日志" if self._log_collapsed else "折叠日志")
        if self._log_collapsed:
            self.log_container.setMaximumHeight(36)
        else:
            self.log_container.setMaximumHeight(16777215)
            self._main_splitter.setSizes([600, 160])

    def append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{ts}] {message}")

    def _safe_dialog_dir(self, hint: str = "") -> str:
        """返回存在的文件对话框起始目录（避免硬编码不存在的盘符）。"""
        if hint:
            p = Path(hint)
            if p.is_dir():
                return str(p)
            if p.parent.is_dir():
                return str(p.parent)
        tools_p = Path(self.ed_install_root.text().strip() or self._default_tools_root) if hasattr(self, "ed_install_root") else Path(self._default_tools_root)
        if tools_p.is_dir():
            return str(tools_p)
        return str(Path.home())

    def closeEvent(self, event) -> None:  # type: ignore[override]
        running = [w for w in list(self._workers) if w.isRunning()]
        if running:
            for w in running:
                w.requestInterruption()
            for w in running:
                w.wait(2500)
            still = [w for w in running if w.isRunning()]
            if still:
                reply = QMessageBox.question(
                    self,
                    "后台任务正在运行",
                    f"当前仍有 {len(still)} 个后台任务（如下载/编译/扫描）尚未结束。\n"
                    "选择「否」继续等待完成，或选择「是」强制关闭窗口。",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
                for w in still:
                    w.terminate()
                    w.wait(1000)
        super().closeEvent(event)

    def _start_worker(
        self,
        desc: str,
        fn: Callable[..., Any],
        on_done: Callable[[Any], None],
        on_error: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        pass_emitters: bool = False,
        disable_widgets: Optional[list[QWidget]] = None,
    ) -> WorkerThread:
        self.lbl_busy_status.setText(f"正在执行：{desc} ...")
        self.append_log(f"开始：{desc}")
        widgets_to_restore = list(disable_widgets or [])
        for wd in widgets_to_restore:
            wd.setEnabled(False)

        worker = WorkerThread(fn, pass_emitters=pass_emitters)
        worker.log_signal.connect(self.append_log)
        if on_progress is not None:
            worker.progress_signal.connect(on_progress)

        def _cleanup() -> None:
            for wd in widgets_to_restore:
                wd.setEnabled(True)
            if worker in self._workers:
                self._workers.remove(worker)
            worker.deleteLater()
            if not self._workers:
                self.lbl_busy_status.setText("空闲")

        def _handle_done(res: Any) -> None:
            _cleanup()
            on_done(res)

        def _handle_error(err: str) -> None:
            _cleanup()
            self.append_log(f"[ERROR] {desc}失败：{err}")
            if on_error:
                on_error(err)
            else:
                QMessageBox.warning(self, "执行失败", f"{desc}失败：\n{err}")

        worker.done_signal.connect(_handle_done)
        worker.error_signal.connect(_handle_error)
        self._workers.append(worker)
        worker.start()
        return worker

    # ------------------------------------------------------------------
    # 页 1：环境与硬件体检
    # ------------------------------------------------------------------
    def _build_page_env(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("环境与硬件体检")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        self.btn_acceptance_report = QPushButton("生成新人验收单")
        self.btn_acceptance_report.clicked.connect(self._open_acceptance_report_dialog)
        self.btn_rescan_env = QPushButton("重新全面体检")
        self.btn_rescan_env.setObjectName("PrimaryBtn")
        self.btn_rescan_env.clicked.connect(self.run_env_scan)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.btn_acceptance_report)
        header.addWidget(self.btn_rescan_env)
        layout.addLayout(header)
        self._last_handshake_result: Optional[HandshakeResult] = None
        self._last_elf_report: Optional[ElfMemoryReport] = None

        # 5 项环境就绪总览条（一眼看清能否开工及下一步）
        readiness_row = QHBoxLayout()
        readiness_row.setSpacing(8)
        self._readiness_cards: list[tuple[QFrame, QLabel, QLabel]] = []
        for placeholder_name in ("编译链", "代码补全", "OpenOCD", "IDE 环境", "硬件下载器"):
            card = QFrame()
            card.setStyleSheet("QFrame { background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; }")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(8, 6, 8, 6)
            c_lay.setSpacing(2)
            lbl_k = QLabel(placeholder_name)
            lbl_k.setStyleSheet("font-weight: 600; color: #24292F; border: none; background: transparent;")
            lbl_v = QLabel("体检中...")
            lbl_v.setWordWrap(True)
            lbl_v.setStyleSheet("font-size: 8.5pt; color: #57606A; border: none; background: transparent;")
            c_lay.addWidget(lbl_k)
            c_lay.addWidget(lbl_v)
            readiness_row.addWidget(card, stretch=1)
            self._readiness_cards.append((card, lbl_k, lbl_v))
        layout.addLayout(readiness_row)

        # 基础路径摘要
        summary_box = QGroupBox("系统环境摘要（只读检测）")
        form = QGridLayout(summary_box)
        self.lbl_vscode_info = QLabel("待扫描")
        self.lbl_settings_info = QLabel("待扫描")
        self.lbl_keil_info = QLabel("待扫描")
        self.lbl_cubemx_info = QLabel("待扫描")
        self.lbl_hpm_info = QLabel("待扫描")
        self.lbl_proxy_info = QLabel("待扫描")
        self.lbl_path_health_info = QLabel("待扫描")
        for lbl in (
            self.lbl_vscode_info,
            self.lbl_settings_info,
            self.lbl_keil_info,
            self.lbl_cubemx_info,
            self.lbl_hpm_info,
            self.lbl_proxy_info,
            self.lbl_path_health_info,
        ):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        form.addWidget(QLabel("VS Code："), 0, 0)
        form.addWidget(self.lbl_vscode_info, 0, 1)
        form.addWidget(QLabel("配置路径："), 1, 0)
        form.addWidget(self.lbl_settings_info, 1, 1)
        form.addWidget(QLabel("Keil 实例："), 2, 0)
        form.addWidget(self.lbl_keil_info, 2, 1)
        form.addWidget(QLabel("CubeMX："), 3, 0)
        form.addWidget(self.lbl_cubemx_info, 3, 1)
        form.addWidget(QLabel("先楫 HPM："), 4, 0)
        form.addWidget(self.lbl_hpm_info, 4, 1)
        form.addWidget(QLabel("系统代理："), 5, 0)
        form.addWidget(self.lbl_proxy_info, 5, 1)
        form.addWidget(QLabel("User PATH："), 6, 0)
        form.addWidget(self.lbl_path_health_info, 6, 1)
        form.setColumnStretch(1, 1)
        layout.addWidget(summary_box)

        # 工具链与 PATH 冲突表
        tools_box = QGroupBox("核心工具链与 PATH 冲突检测")
        tools_layout = QVBoxLayout(tools_box)
        self.tbl_tools = QTableWidget(0, 5)
        self.tbl_tools.setHorizontalHeaderLabels(["工具", "状态", "版本", "当前命中路径", "诊断与冲突说明"])
        self.tbl_tools.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_tools.setAlternatingRowColors(True)
        self.tbl_tools.verticalHeader().setVisible(False)
        hdr = self.tbl_tools.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        tools_layout.addWidget(self.tbl_tools)
        layout.addWidget(tools_box, stretch=3)

        # 下半区：硬件表 + OpenOCD 握手测试
        hw_row = QHBoxLayout()

        hw_box = QGroupBox("已接入 USB 下载器与串口 (COMx)")
        hw_layout = QVBoxLayout(hw_box)
        self.tbl_hw = QTableWidget(0, 3)
        self.tbl_hw.setHorizontalHeaderLabels(["类型", "设备名称", "端口 / 推荐配置"])
        self.tbl_hw.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_hw.verticalHeader().setVisible(False)
        hw_hdr = self.tbl_hw.horizontalHeader()
        hw_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hw_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hw_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hw_layout.addWidget(self.tbl_hw)
        hw_row.addWidget(hw_box, stretch=3)

        ocd_box = QGroupBox("一键 OpenOCD 硬件握手测试")
        ocd_layout = QFormLayout(ocd_box)
        self.ed_handshake_ocd = QLineEdit()
        self.ed_handshake_ocd.setPlaceholderText("自动填充检测到的完整版 openocd.exe")
        self.cb_handshake_iface = QComboBox()
        self.cb_handshake_iface.addItems([
            "interface/cmsis-dap.cfg",
            "interface/stlink.cfg",
            "interface/jlink.cfg",
        ])
        self.cb_handshake_target = QComboBox()
        self.cb_handshake_target.addItems([
            "target/stm32h7x.cfg",
            "target/stm32f4x.cfg",
            "target/stm32f1x.cfg",
            "target/stm32g4x.cfg",
            "target/stm32l4x.cfg",
            "target/stm32f7x.cfg",
        ])
        self.btn_handshake = QPushButton("执行硬件握手测试")
        self.btn_handshake.setObjectName("PrimaryBtn")
        self.btn_handshake.clicked.connect(self._run_openocd_handshake)
        self.lbl_handshake_result = QLabel("尚未测试")
        self.lbl_handshake_result.setWordWrap(True)

        ocd_layout.addRow("OpenOCD：", self.ed_handshake_ocd)
        ocd_layout.addRow("下载器：", self.cb_handshake_iface)
        ocd_layout.addRow("目标芯片：", self.cb_handshake_target)
        ocd_layout.addRow("", self.btn_handshake)
        ocd_layout.addRow("诊断结果：", self.lbl_handshake_result)
        hw_row.addWidget(ocd_box, stretch=2)

        layout.addLayout(hw_row, stretch=2)
        return page

    def run_env_scan(self) -> None:
        self.btn_rescan_env.setEnabled(False)

        def _done(report: EnvironmentReport) -> None:
            self.btn_rescan_env.setEnabled(True)
            self.env_report = report
            self._render_env_report(report)
            self._sync_detected_paths_to_forms(report)
            self.append_log("环境与硬件体检完成。")

        def _err(msg: str) -> None:
            self.btn_rescan_env.setEnabled(True)
            QMessageBox.warning(self, "体检失败", msg)

        self._start_worker("环境与硬件体检", scan_environment, _done, _err)

    def _render_env_report(self, report: EnvironmentReport) -> None:
        # 更新 5 项环境就绪总览条
        readiness = compute_readiness_summary(report)
        badge_styles = {
            "ok": ("#1A7F37", "#F0FFF4", "#B7E4C7", "[就绪] "),
            "warn": ("#9A6700", "#FFFBEB", "#F3D9A4", "[注意] "),
            "err": ("#CF222E", "#FFF5F5", "#F5B7B1", "[缺失] "),
        }
        for idx, (name, st, detail) in enumerate(readiness):
            if idx >= len(self._readiness_cards):
                break
            card, lbl_k, lbl_v = self._readiness_cards[idx]
            fg, bg, border, prefix = badge_styles.get(st, ("#24292F", "#F6F8FA", "#D0D7DE", ""))
            card.setStyleSheet(f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 4px; }}")
            lbl_k.setStyleSheet(f"font-weight: 600; color: {fg}; border: none; background: transparent;")
            lbl_k.setText(f"{prefix}{name}")
            lbl_v.setText(detail)

        if report.vscode.found:
            self.lbl_vscode_info.setText(f"已安装：{report.vscode.code_cmd}")
        else:
            self.lbl_vscode_info.setText("未检测到 code.cmd")
        self.lbl_settings_info.setText(
            f"settings.json: {report.vscode.settings_json} | keybindings.json: {report.vscode.keybindings_json}"
        )

        self.lbl_keil_info.setText(report.keil.note)
        self.lbl_cubemx_info.setText(report.cubemx.note)
        if report.hpm_sdks:
            self.lbl_hpm_info.setText(
                f"探测到 {len(report.hpm_sdks)} 套 sdk_env：" + " | ".join(s.display_label for s in report.hpm_sdks)
            )
        else:
            self.lbl_hpm_info.setText("未检测到先楫 HPM sdk_env（如需开发 HPM6750 等 RISC-V 可在第 3 页一键下载）")

        if report.proxy.enabled and report.proxy.url:
            self.lbl_proxy_info.setText(f"已启用（只读检测）：{report.proxy.url}")
        else:
            self.lbl_proxy_info.setText("未启用系统代理（直连，下载将自动启用国内镜像回退）")

        path_len = report.user_path_length
        entry_cnt = len(report.user_path_entries)
        if path_len >= 1500:
            self.lbl_path_health_info.setStyleSheet("color: #9A6700; font-weight: 600;")
            self.lbl_path_health_info.setText(
                f"共 {entry_cnt} 条 / {path_len} 字符（偏长，建议避免超过 Windows 2048 字符上限）"
            )
        else:
            self.lbl_path_health_info.setStyleSheet("color: #24292F;")
            self.lbl_path_health_info.setText(f"共 {entry_cnt} 条 / {path_len} 字符（正常）")

        status_text_map = {
            "ok": "正常",
            "warning": "警告",
            "conflict": "冲突/异常",
            "missing": "缺失",
        }
        self.tbl_tools.setRowCount(len(report.tools))
        for row, tool in enumerate(report.tools):
            it_name = QTableWidgetItem(tool.name)
            it_status = QTableWidgetItem(status_text_map.get(tool.status, tool.status))
            _set_status_item(it_status, tool.status)
            it_ver = QTableWidgetItem(tool.version or "-")
            it_path = QTableWidgetItem(tool.active_path or "未命中")

            notes = list(tool.issues)
            if not notes and tool.candidates:
                active = next((c for c in tool.candidates if c.active), tool.candidates[0])
                notes.append(active.note or f"来源：{active.source}")
            it_note = QTableWidgetItem("；".join(notes))
            if tool.status in ("conflict", "missing"):
                it_note.setForeground(QColor("#CF222E"))

            for col, it in enumerate((it_name, it_status, it_ver, it_path, it_note)):
                self.tbl_tools.setItem(row, col, it)

        hw_rows = report.probes + report.com_ports
        self.tbl_hw.setRowCount(len(hw_rows))
        for row, dev in enumerate(hw_rows):
            self.tbl_hw.setItem(row, 0, QTableWidgetItem(dev.kind))
            self.tbl_hw.setItem(row, 1, QTableWidgetItem(dev.name))
            extra = dev.port or dev.recommended_interface
            self.tbl_hw.setItem(row, 2, QTableWidgetItem(extra))

    def _sync_detected_paths_to_forms(self, report: EnvironmentReport) -> None:
        # 代理自动同步到下载页
        if report.proxy.enabled and report.proxy.url:
            self.chk_proxy_enable.setChecked(True)
            if not self.ed_proxy_url.text().strip():
                self.ed_proxy_url.setText(report.proxy.url)
        else:
            self.chk_proxy_enable.setChecked(False)

        # 挑选最佳工具路径（OpenOCD 优先选非 conflict 完整版）
        tool_map = {t.name: t for t in report.tools}
        best_ocd = ""
        ocd_tool = tool_map.get("openocd")
        if ocd_tool:
            good_cands = [c for c in ocd_tool.candidates if c.status == "ok"]
            best_ocd = good_cands[0].path if good_cands else ocd_tool.active_path

        cfg_edits = [
            self.ed_cfg_clangd,
            self.ed_cfg_ninja,
            self.ed_cfg_openocd,
            self.ed_cfg_arm_bin,
            self.ed_cfg_segger_embuild,
            self.ed_cfg_riscv_gdb,
            self.ed_cfg_default_svd,
        ]
        for ed in cfg_edits:
            ed.blockSignals(True)
        try:
            if best_ocd:
                if not self.ed_handshake_ocd.text().strip():
                    self.ed_handshake_ocd.setText(best_ocd)
                if not self.ed_cfg_openocd.text().strip():
                    self.ed_cfg_openocd.setText(best_ocd)

            if tool_map.get("clangd") and tool_map["clangd"].active_path and not self.ed_cfg_clangd.text().strip():
                self.ed_cfg_clangd.setText(tool_map["clangd"].active_path)
            if tool_map.get("ninja") and tool_map["ninja"].active_path and not self.ed_cfg_ninja.text().strip():
                self.ed_cfg_ninja.setText(tool_map["ninja"].active_path)
            if tool_map.get("arm-none-eabi-gcc") and tool_map["arm-none-eabi-gcc"].active_path:
                gcc_bin = str(Path(tool_map["arm-none-eabi-gcc"].active_path).parent)
                if not self.ed_cfg_arm_bin.text().strip():
                    self.ed_cfg_arm_bin.setText(gcc_bin)

            if not self.ed_cfg_riscv_gdb.text().strip():
                for sdk in report.hpm_sdks:
                    if sdk.gdb_exe:
                        self.ed_cfg_riscv_gdb.setText(sdk.gdb_exe)
                        break
            if not self.ed_cfg_default_svd.text().strip():
                svd_local_dir = Path(self.ed_install_root.text().strip() or self._default_tools_root) / "svd"
                svd_hit = find_svd_for_chip("STM32F407", [svd_local_dir]) or find_svd_for_chip("STM32H743", [svd_local_dir])
                if svd_hit:
                    self.ed_cfg_default_svd.setText(svd_hit)
        finally:
            for ed in cfg_edits:
                ed.blockSignals(False)

        self._populate_keil_installations(report.keil.installations)
        self._populate_hpm_sdks(report.hpm_sdks)
        self._refresh_downloader_tool_status(report)
        self._refresh_local_svd_inventory()
        self._refresh_vscode_config_preview()
        self._sync_flash_panel_defaults()

        # 按检测到的首个下载器设置默认接口
        if report.probes:
            first_iface = report.probes[0].recommended_interface
            idx = self.cb_handshake_iface.findText(first_iface)
            if idx >= 0:
                self.cb_handshake_iface.setCurrentIndex(idx)
            if "stlink" in first_iface:
                self.cb_keil_probe.setCurrentText("ST-Link")
                self.cb_proj_probe.setCurrentText("ST-Link")
            else:
                self.cb_keil_probe.setCurrentText("DAP-Link")
                self.cb_proj_probe.setCurrentText("DAP-Link")

    def _run_openocd_handshake(self) -> None:
        ocd = self.ed_handshake_ocd.text().strip()
        iface = self.cb_handshake_iface.currentText().strip()
        target = self.cb_handshake_target.currentText().strip()
        if not ocd:
            QMessageBox.information(self, "提示", "请先填写或扫描 OpenOCD 路径。")
            return
        self.btn_handshake.setEnabled(False)
        self.lbl_handshake_result.setText("正在执行 OpenOCD 探测...")

        def _done(res) -> None:
            self.btn_handshake.setEnabled(True)
            self._last_handshake_result = res
            color = {"CONNECTED": "#1A7F37", "PROBE_ONLY": "#9A6700"}.get(res.status, "#CF222E")
            self.lbl_handshake_result.setStyleSheet(f"color: {color}; font-weight: 600;")
            self.lbl_handshake_result.setText(f"{res.summary}\n{res.detail}")
            self.append_log(f"OpenOCD 握手结果 [{res.status}]：{res.summary}")
            if res.raw_output:
                self.append_log(res.raw_output)

        def _err(msg: str) -> None:
            self.btn_handshake.setEnabled(True)
            self.lbl_handshake_result.setText(f"测试异常：{msg}")

        self._start_worker(
            "OpenOCD 硬件握手测试",
            lambda: test_openocd_handshake(ocd, iface, target),
            _done,
            _err,
        )

    def _open_acceptance_report_dialog(self) -> None:
        if self.env_report is None:
            QMessageBox.information(self, "提示", "请先等待本机环境体检完成，再导出新人验收单。")
            return
        ext_summary = compute_extensions_summary(self.ext_items) if self.ext_items else None

        dlg = QDialog(self)
        dlg.setWindowTitle("战队新人开发环境一键验收单")
        dlg.resize(780, 560)
        lay = QVBoxLayout(dlg)

        top = QHBoxLayout()
        ed_member = QLineEdit()
        ed_member.setPlaceholderText("可选：填写姓名/学号或工位备注，例如 电控组 张三")
        top.addWidget(QLabel("成员备注："))
        top.addWidget(ed_member, stretch=1)
        lay.addLayout(top)

        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setStyleSheet("font-family: 'Consolas', 'Cascadia Mono', monospace; font-size: 9pt;")
        lay.addWidget(txt, stretch=1)

        def _regen() -> None:
            md = generate_newcomer_acceptance_report(
                env_report=self.env_report,
                ext_summary=ext_summary,
                handshake_result=self._last_handshake_result,
                member_tag=ed_member.text().strip(),
            )
            txt.setPlainText(md)

        ed_member.textChanged.connect(lambda _s: _regen())
        _regen()

        btns = QHBoxLayout()
        btn_copy = QPushButton("复制到剪贴板")
        btn_copy.setObjectName("PrimaryBtn")
        btn_save = QPushButton("导出为 Markdown (.md)...")
        btn_close = QPushButton("关闭")

        def _copy() -> None:
            QApplication.clipboard().setText(txt.toPlainText())
            self.append_log("已复制新人环境验收单到剪贴板。")
            QMessageBox.information(dlg, "已复制", "验收单已复制到剪贴板，可直接粘贴发群核验。")

        def _save() -> None:
            dest, _ = QFileDialog.getSaveFileName(
                dlg,
                "保存新人环境验收单",
                str(self.app_dir / f"env_acceptance_{datetime.now().strftime('%Y%m%d_%H%M')}.md"),
                "Markdown (*.md);;Text (*.txt)",
            )
            if dest:
                Path(dest).write_text(txt.toPlainText(), encoding="utf-8")
                self.append_log(f"已导出新人验收单：{dest}")
                QMessageBox.information(dlg, "导出成功", f"已保存至：\n{dest}")

        btn_copy.clicked.connect(_copy)
        btn_save.clicked.connect(_save)
        btn_close.clicked.connect(dlg.accept)
        btns.addWidget(btn_copy)
        btns.addWidget(btn_save)
        btns.addStretch()
        btns.addWidget(btn_close)
        lay.addLayout(btns)
        dlg.exec()

    # ------------------------------------------------------------------
    # 页 2：VS Code 插件管理
    # ------------------------------------------------------------------
    def _build_page_extensions(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("VS Code 插件管理")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)

        # 插件健康汇总与操作收益提示
        self.lbl_ext_summary = QLabel("点击“刷新插件与孤儿目录”查看全家桶就绪率、冲突数及残留体积。")
        self.lbl_ext_summary.setStyleSheet(
            "background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; padding: 6px 10px; color: #24292F;"
        )
        self.lbl_ext_summary.setWordWrap(True)
        layout.addWidget(self.lbl_ext_summary)

        ext_hint = QLabel(
            "操作效果说明：卸载与 clangd 冲突的 C/C++ 插件（cpptools）可消除跳转抢占、卡顿和假红线；"
            "清理孤儿目录仅删除未在 extensions.json 注册的磁盘残留文件夹，安全释放空间。"
        )
        ext_hint.setStyleSheet("color: #57606A;")
        ext_hint.setWordWrap(True)
        layout.addWidget(ext_hint)

        bar = QHBoxLayout()
        self.btn_scan_ext = QPushButton("刷新插件与孤儿目录")
        self.btn_scan_ext.clicked.connect(self._scan_extensions_action)
        self.btn_sel_conflict = QPushButton("勾选全部冲突与冗余")
        self.btn_sel_conflict.clicked.connect(self._select_conflict_extensions)
        self.btn_uninstall_ext = QPushButton("卸载已勾选插件")
        self.btn_uninstall_ext.setObjectName("DangerBtn")
        self.btn_uninstall_ext.clicked.connect(self._uninstall_selected_extensions)
        self.btn_clean_orphans = QPushButton("一键清理孤儿目录")
        self.btn_clean_orphans.setObjectName("DangerBtn")
        self.btn_clean_orphans.clicked.connect(self._clean_orphan_dirs_action)
        self.btn_install_bundle = QPushButton("一键安装 CMake + clangd + Cortex-Debug 全家桶")
        self.btn_install_bundle.setObjectName("PrimaryBtn")
        self.btn_install_bundle.clicked.connect(self._install_recommended_bundle)

        for btn in (
            self.btn_scan_ext,
            self.btn_sel_conflict,
            self.btn_uninstall_ext,
            self.btn_clean_orphans,
            self.btn_install_bundle,
        ):
            bar.addWidget(btn)
        bar.addStretch()
        layout.addLayout(bar)

        self.tbl_ext = QTableWidget(0, 5)
        self.tbl_ext.setHorizontalHeaderLabels(["选择", "插件 ID / 目录名", "版本", "分类", "嵌入式规则说明"])
        self.tbl_ext.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_ext.setAlternatingRowColors(True)
        self.tbl_ext.verticalHeader().setVisible(False)
        hdr = self.tbl_ext.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tbl_ext)

        return page

    def _get_vscode_paths(self) -> tuple[str, str]:
        if self.env_report:
            return self.env_report.vscode.code_cmd, self.env_report.vscode.extensions_dir
        from core.env_scanner import detect_vscode

        vc = detect_vscode()
        return vc.code_cmd, vc.extensions_dir

    def _scan_extensions_action(self) -> None:
        code_cmd, ext_dir = self._get_vscode_paths()
        if not code_cmd:
            QMessageBox.warning(self, "提示", "未检测到 VS Code (code.cmd)，请先在体检页确认安装路径。")
            return

        def _done(items: list[ExtensionItem]) -> None:
            self.ext_items = items
            self._render_extensions_table(items)
            summary = compute_extensions_summary(items)
            missing = summary["missing_bundle"]
            missing_txt = f"（还缺：{', '.join(missing)}）" if missing else "（核心全家桶已齐全）"
            self.lbl_ext_summary.setText(
                f"插件健康汇总：全家桶 {summary['bundle_installed']}/{summary['bundle_total']}{missing_txt}  |  "
                f"与 clangd 冲突：{summary['conflict_count']} 个  |  "
                f"重复冗余：{summary['redundant_count']} 个  |  "
                f"磁盘孤儿残留：{summary['orphan_count']} 个（可释放约 {summary['orphan_mb']} MB）"
            )
            self.append_log(
                f"插件扫描完成：共 {summary['total']} 项（冲突 {summary['conflict_count']}，孤儿 {summary['orphan_count']} / {summary['orphan_mb']} MB）。"
            )

        self._start_worker("扫描 VS Code 插件与孤儿目录", lambda: scan_extensions(code_cmd, ext_dir), _done)

    def _render_extensions_table(self, items: list[ExtensionItem]) -> None:
        cat_labels = {
            "recommended": "推荐保留",
            "conflict": "与 clangd 冲突",
            "redundant": "重复冗余",
            "orphan": "孤儿目录",
            "normal": "常规",
        }
        self.tbl_ext.setRowCount(len(items))
        for row, item in enumerate(items):
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk_item.setCheckState(Qt.CheckState.Unchecked)
            self.tbl_ext.setItem(row, 0, chk_item)
            self.tbl_ext.setItem(row, 1, QTableWidgetItem(item.ext_id))
            self.tbl_ext.setItem(row, 2, QTableWidgetItem(item.version))
            cat_it = QTableWidgetItem(cat_labels.get(item.category, item.category))
            _set_status_item(cat_it, item.category)
            self.tbl_ext.setItem(row, 3, cat_it)
            self.tbl_ext.setItem(row, 4, QTableWidgetItem(item.note))

    def _select_conflict_extensions(self) -> None:
        for row, item in enumerate(self.ext_items):
            cell = self.tbl_ext.item(row, 0)
            if cell is None:
                continue
            if item.category in ("conflict", "redundant"):
                cell.setCheckState(Qt.CheckState.Checked)

    def _uninstall_selected_extensions(self) -> None:
        code_cmd, _ = self._get_vscode_paths()
        if not code_cmd:
            return
        targets = []
        for row, item in enumerate(self.ext_items):
            cell = self.tbl_ext.item(row, 0)
            if cell and cell.checkState() == Qt.CheckState.Checked and item.category != "orphan":
                targets.append(item.ext_id)
        if not targets:
            QMessageBox.information(self, "提示", "请先勾选要卸载的激活插件（孤儿目录请使用清理孤儿按钮）。")
            return
        reply = QMessageBox.question(
            self,
            "确认卸载",
            f"确定卸载以下 {len(targets)} 个插件？\n" + "\n".join(targets),
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._start_worker(
            f"批量卸载 {len(targets)} 个插件",
            lambda log_cb, _prog: uninstall_extensions(code_cmd, targets, log_cb=log_cb),
            lambda _res: self._scan_extensions_action(),
            pass_emitters=True,
        )

    def _clean_orphan_dirs_action(self) -> None:
        _, ext_dir = self._get_vscode_paths()
        orphans = [item.location for item in self.ext_items if item.category == "orphan" and item.location]
        if not orphans:
            QMessageBox.information(self, "提示", "当前未发现孤儿插件目录（可先点击刷新扫描）。")
            return
        preview = "\n".join(Path(p).name for p in orphans[:10])
        if len(orphans) > 10:
            preview += f"\n... 及另外 {len(orphans) - 10} 个目录"
        reply = QMessageBox.question(
            self,
            "确认清理孤儿目录",
            f"发现 {len(orphans)} 个未在 extensions.json 中注册的残留目录，确定全部删除？\n{preview}",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._start_worker(
            "清理孤儿插件目录",
            lambda log_cb, _prog: clean_orphan_dirs(ext_dir, orphans, log_cb=log_cb),
            lambda _r: self._scan_extensions_action(),
            pass_emitters=True,
        )

    def _install_recommended_bundle(self) -> None:
        code_cmd, _ = self._get_vscode_paths()
        if not code_cmd:
            QMessageBox.warning(self, "提示", "未检测到 VS Code (code.cmd)。")
            return
        ext_ids = [ext_id for ext_id, _ in RECOMMENDED_BUNDLE]
        self._start_worker(
            "安装 CMake + clangd + Cortex-Debug 全家桶",
            lambda log_cb, _prog: install_extensions(code_cmd, ext_ids, log_cb=log_cb),
            lambda _r: self._scan_extensions_action(),
            pass_emitters=True,
        )

    # ------------------------------------------------------------------
    # 页 3：工具链与离线包
    # ------------------------------------------------------------------
    def _build_page_downloader(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        title = QLabel("工具链下载、User PATH 前置与离线包管理")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        layout.addWidget(title)

        # 目录与代理设置
        cfg_box = QGroupBox("安装目录与网络代理")
        cfg_grid = QGridLayout(cfg_box)
        self.ed_install_root = QLineEdit(self._default_tools_root)
        btn_browse_root = QPushButton("选择目录...")
        btn_browse_root.clicked.connect(self._browse_install_root)

        self.chk_proxy_enable = QCheckBox("启用代理")
        self.ed_proxy_url = QLineEdit()
        self.ed_proxy_url.setPlaceholderText("例如 http://127.0.0.1:7890（留空或取消勾选则直连）")

        cfg_grid.addWidget(QLabel("安装根目录："), 0, 0)
        cfg_grid.addWidget(self.ed_install_root, 0, 1)
        cfg_grid.addWidget(btn_browse_root, 0, 2)
        cfg_grid.addWidget(self.chk_proxy_enable, 1, 0)
        cfg_grid.addWidget(self.ed_proxy_url, 1, 1, 1, 2)
        cfg_grid.setColumnStretch(1, 1)
        layout.addWidget(cfg_box)

        # 工具链下载表（新增“本机当前状态”列，避免重复下载）
        tc_box = QGroupBox("核心工具链下载解压（解压至自定义根目录，绝不硬编码 C 盘）")
        tc_layout = QVBoxLayout(tc_box)

        self.tbl_dl = QTableWidget(len(TOOLCHAIN_CATALOG), 5)
        self.tbl_dl.setHorizontalHeaderLabels(["选择", "工具名称", "本机状态", "版本策略", "说明"])
        self.tbl_dl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_dl.verticalHeader().setVisible(False)
        hdr = self.tbl_dl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)

        for row, spec in enumerate(TOOLCHAIN_CATALOG):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.tbl_dl.setItem(row, 0, chk)
            self.tbl_dl.setItem(row, 1, QTableWidgetItem(spec.display_name))
            self.tbl_dl.setItem(row, 2, QTableWidgetItem("待体检"))
            self.tbl_dl.setItem(row, 3, QTableWidgetItem(spec.version))
            self.tbl_dl.setItem(row, 4, QTableWidgetItem(spec.description))
        self.tbl_dl.setMinimumHeight(235)
        tc_layout.addWidget(self.tbl_dl)

        dl_bar = QHBoxLayout()
        self.btn_dl_selected = QPushButton("下载并解压勾选工具")
        self.btn_dl_selected.setObjectName("PrimaryBtn")
        self.btn_dl_selected.clicked.connect(self._download_selected_tools)
        self.btn_prepend_path = QPushButton("将检测/已装工具 bin 前置写入 User PATH（自动备份）")
        self.btn_prepend_path.clicked.connect(self._prepend_user_path_action)
        dl_bar.addWidget(self.btn_dl_selected)
        dl_bar.addWidget(self.btn_prepend_path)
        dl_bar.addStretch()
        tc_layout.addLayout(dl_bar)

        path_effect_hint = QLabel(
            "前置写入效果：让新开终端和 VS Code 优先找到你在此安装的完整版工具；写入前自动快照备份原 User PATH，不删旧路径、不修改系统 Machine PATH。"
        )
        path_effect_hint.setStyleSheet("color: #57606A;")
        path_effect_hint.setWordWrap(True)
        tc_layout.addWidget(path_effect_hint)

        prog_row = QHBoxLayout()
        self.dl_progress = QProgressBar()
        self.dl_progress.setValue(0)
        self.lbl_dl_speed = QLabel("就绪")
        self.lbl_dl_speed.setFixedWidth(180)
        prog_row.addWidget(self.dl_progress, stretch=1)
        prog_row.addWidget(self.lbl_dl_speed)
        tc_layout.addLayout(prog_row)
        layout.addWidget(tc_box)

        # 下半双栏：独立 SVD 库 + Keil Pack 离线镜像安装
        bottom_row = QHBoxLayout()

        svd_box = QGroupBox("免 Keil 独立 .svd 芯片寄存器库（cmsis-svd-data）")
        svd_layout = QFormLayout(svd_box)
        svd_purpose = QLabel("用途：仅用于纯 VS Code 调试时查看外设寄存器位域（1~4 MB），无需装 Keil。")
        svd_purpose.setStyleSheet("color: #0969DA;")
        svd_purpose.setWordWrap(True)
        self.cb_svd_chip = QComboBox()
        self.cb_svd_chip.setEditable(True)
        self.cb_svd_chip.addItems(list(SVD_CATALOG.keys()))
        self.btn_dl_svd = QPushButton("拉取 .svd 到 <根目录>\\svd\\")
        self.btn_dl_svd.setObjectName("PrimaryBtn")
        self.btn_dl_svd.clicked.connect(self._download_svd_action)
        self.lbl_svd_status = QLabel("支持手输或下拉选择芯片型号，供 Cortex-Debug 外设视图使用。")
        self.lbl_svd_status.setWordWrap(True)
        self.lbl_local_svds = QLabel("本机独立 SVD 目录：待扫描")
        self.lbl_local_svds.setStyleSheet("color: #57606A;")
        self.lbl_local_svds.setWordWrap(True)
        svd_layout.addRow(svd_purpose)
        svd_layout.addRow("芯片型号：", self.cb_svd_chip)
        svd_layout.addRow("", self.btn_dl_svd)
        svd_layout.addRow("当前状态：", self.lbl_svd_status)
        svd_layout.addRow("已有清点：", self.lbl_local_svds)
        bottom_row.addWidget(svd_box, stretch=1)

        pack_box = QGroupBox(f"Keil Pack 镜像离线安装（共 {len(KEIL_PACK_REPOS)} 项，支持无代理加速与按需配置到 Keil）")
        pack_layout = QFormLayout(pack_box)
        pack_purpose = QLabel("用途：仅给 Keil MDK-ARM 安装芯片支持包用；纯 VS Code + CubeMX 用户可忽略此栏。")
        pack_purpose.setStyleSheet("color: #57606A;")
        pack_purpose.setWordWrap(True)

        cat_row = QHBoxLayout()
        self.cb_pack_category = QComboBox()
        self.cb_pack_category.addItems(KEIL_PACK_CATEGORIES)
        self.cb_pack_category.currentTextChanged.connect(self._filter_pack_list)
        self.cb_pack_family = QComboBox()
        cat_row.addWidget(self.cb_pack_category, stretch=1)
        cat_row.addWidget(self.cb_pack_family, stretch=2)

        keil_row = QHBoxLayout()
        self.cb_keil_instance = QComboBox()
        self.cb_keil_instance.currentIndexChanged.connect(self._on_keil_instance_changed)
        btn_rescan_keil = QPushButton("重新探测")
        btn_rescan_keil.clicked.connect(self._rescan_keil_instances_action)
        btn_add_keil_dir = QPushButton("选目录...")
        btn_add_keil_dir.clicked.connect(self._browse_keil_directory_action)
        keil_row.addWidget(self.cb_keil_instance, stretch=1)
        keil_row.addWidget(btn_rescan_keil)
        keil_row.addWidget(btn_add_keil_dir)

        self.lbl_keil_target_detail = QLabel("待探测本机 Keil 实例...")
        self.lbl_keil_target_detail.setWordWrap(True)
        self.lbl_keil_target_detail.setStyleSheet("color: #57606A;")

        self.lbl_keil_installed_packs = QLabel("已安装 Pack 清点：待检测")
        self.lbl_keil_installed_packs.setWordWrap(True)
        self.lbl_keil_installed_packs.setStyleSheet("color: #57606A;")

        self.chk_install_to_keil = QCheckBox("下载完成后自动安装并配置到上方选中的 Keil MDK-ARM（取消则仅下载 .pack）")
        self.chk_install_to_keil.setChecked(True)

        pack_btn_row = QHBoxLayout()
        self.btn_dl_pack = QPushButton("下载 Pack（按勾选决定是否配置到 Keil）")
        self.btn_dl_pack.setObjectName("PrimaryBtn")
        self.btn_dl_pack.clicked.connect(self._download_keil_pack_action)
        self.btn_install_local_pack = QPushButton("将本地 .pack 配置到所选 Keil...")
        self.btn_install_local_pack.clicked.connect(self._install_local_pack_action)
        pack_btn_row.addWidget(self.btn_dl_pack)
        pack_btn_row.addWidget(self.btn_install_local_pack)

        pack_layout.addRow(pack_purpose)
        pack_layout.addRow("Pack 分类/型号：", cat_row)
        pack_layout.addRow("目标 Keil 实例：", keil_row)
        pack_layout.addRow("实例详情：", self.lbl_keil_target_detail)
        pack_layout.addRow("已装 Pack：", self.lbl_keil_installed_packs)
        pack_layout.addRow("", self.chk_install_to_keil)
        pack_layout.addRow("", pack_btn_row)
        bottom_row.addWidget(pack_box, stretch=2)

        self._filter_pack_list("全部")

        layout.addLayout(bottom_row)
        layout.addStretch()

        scroll.setWidget(page)
        return scroll

    def _current_proxy_url(self) -> str:
        if not self.chk_proxy_enable.isChecked():
            return ""
        return self.ed_proxy_url.text().strip()

    def _browse_install_root(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择工具安装根目录", self.ed_install_root.text() or "E:\\")
        if chosen:
            self.ed_install_root.setText(chosen)
            self._refresh_local_svd_inventory()

    def _refresh_downloader_tool_status(self, report: EnvironmentReport) -> None:
        key_to_tool = {
            "openocd": "openocd",
            "clangd": "clangd",
            "ninja": "ninja",
            "cmake": "cmake",
            "arm-gcc": "arm-none-eabi-gcc",
        }
        tool_map = {t.name: t for t in report.tools}
        for row, spec in enumerate(TOOLCHAIN_CATALOG):
            if spec.key == "hpm-sdk-env":
                if report.hpm_sdks:
                    top_sdk = report.hpm_sdks[0]
                    it = QTableWidgetItem(f"已装 {len(report.hpm_sdks)} 套 (最新 v{top_sdk.version or '?'})")
                    _set_status_item(it, "ok")
                else:
                    it = QTableWidgetItem("未安装")
                    _set_status_item(it, "missing")
                self.tbl_dl.setItem(row, 2, it)
                continue
            t = tool_map.get(key_to_tool.get(spec.key, spec.key))
            if t is None or not t.found:
                it = QTableWidgetItem("未安装")
                _set_status_item(it, "missing")
            elif t.status == "conflict":
                has_good = any(c.status == "ok" for c in t.candidates)
                it = QTableWidgetItem("已有完整版(PATH冲突)" if has_good else "裁剪版/异常")
                _set_status_item(it, "conflict")
            elif t.status == "warning":
                it = QTableWidgetItem(f"已装({t.version})·未加PATH")
                _set_status_item(it, "warning")
            else:
                it = QTableWidgetItem(f"已就绪 ({t.version})")
                _set_status_item(it, "ok")
            self.tbl_dl.setItem(row, 2, it)

    def _refresh_local_svd_inventory(self) -> None:
        root = Path(self.ed_install_root.text().strip() or self._default_tools_root)
        svds = list_local_svd_files(root / "svd")
        if svds:
            preview = ", ".join(svds[:6]) + (f" 等共 {len(svds)} 个" if len(svds) > 6 else f"（共 {len(svds)} 个）")
            self.lbl_local_svds.setText(f"{root / 'svd'}：{preview}")
        else:
            self.lbl_local_svds.setText(f"{root / 'svd'} 暂无独立 .svd 文件")

    def _on_download_progress(self, downloaded: int, total: int, speed: str) -> None:
        if total > 0:
            pct = int(downloaded * 100 / total)
            self.dl_progress.setRange(0, 100)
            self.dl_progress.setValue(min(pct, 100))
            self.lbl_dl_speed.setText(f"{downloaded / 1048576:.1f}/{total / 1048576:.1f} MB ({speed})")
        else:
            self.dl_progress.setRange(0, 0)
            self.lbl_dl_speed.setText(f"{downloaded / 1048576:.1f} MB ({speed})")

    def _download_selected_tools(self) -> None:
        selected_specs = []
        for row, spec in enumerate(TOOLCHAIN_CATALOG):
            it = self.tbl_dl.item(row, 0)
            if it and it.checkState() == Qt.CheckState.Checked:
                selected_specs.append(spec)
        if not selected_specs:
            QMessageBox.information(self, "提示", "请先勾选要下载的工具链。")
            return

        install_root = self.ed_install_root.text().strip() or self._default_tools_root
        proxy = self._current_proxy_url()

        def _task(log_cb, prog_cb) -> dict[str, str]:
            installed: dict[str, str] = {}
            for spec in selected_specs:
                bin_dir = download_and_install_tool(
                    spec=spec,
                    install_root=install_root,
                    proxy_url=proxy,
                    progress_cb=prog_cb,
                    log_cb=log_cb,
                )
                installed[spec.key] = str(bin_dir)
            return installed

        def _done(installed: dict[str, str]) -> None:
            self.installed_tool_bins.update(installed)
            self.dl_progress.setRange(0, 100)
            self.dl_progress.setValue(100)
            self.lbl_dl_speed.setText("下载解压完成")
            QMessageBox.information(
                self,
                "安装完成",
                "已完成以下工具解压（可点击前置写入 User PATH）：\n"
                + "\n".join(f"{k}: {v}" for k, v in installed.items()),
            )

        self._start_worker(
            f"下载工具链 ({len(selected_specs)} 项)",
            _task,
            _done,
            on_progress=self._on_download_progress,
            pass_emitters=True,
            disable_widgets=[self.btn_dl_selected, self.btn_dl_svd, self.btn_dl_pack],
        )

    def _prepend_user_path_action(self) -> None:
        dirs = list(self.installed_tool_bins.values())
        if not dirs:
            root = Path(self.ed_install_root.text().strip() or self._default_tools_root)
            if root.is_dir():
                for spec in TOOLCHAIN_CATALOG:
                    sub = root / spec.target_subdir
                    if sub.is_dir():
                        for exe in sub.rglob(spec.expected_exe):
                            dirs.append(str(exe.parent.resolve()))
                            break
        if not dirs:
            QMessageBox.information(
                self,
                "提示",
                f"在 {self.ed_install_root.text()} 下未发现待前置的工具 bin 目录，请先下载工具或确认根目录。",
            )
            return

        reply = QMessageBox.question(
            self,
            "确认前置写入当前用户 User PATH",
            "将自动备份现有 User PATH，并把以下目录前置（不删除原有路径，不修改 Machine PATH）：\n\n"
            + "\n".join(dirs),
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def _done(res: tuple[str, str]) -> None:
            snap_id, _ = res
            self.append_log(f"User PATH 前置写入完成（备份快照：{snap_id}），新开终端/VS Code 生效。")
            self._refresh_snapshots_table()
            QMessageBox.information(self, "成功", f"已前置写入 User PATH，并保存快照 {snap_id}。")

        self._start_worker(
            "前置写入当前用户 User PATH",
            lambda: prepend_dirs_to_user_path(dirs, self.backup_mgr),
            _done,
            disable_widgets=[self.btn_prepend_path],
        )

    def _download_svd_action(self) -> None:
        chip = self.cb_svd_chip.currentText().strip()
        if not chip:
            return
        install_root = self.ed_install_root.text().strip() or self._default_tools_root
        proxy = self._current_proxy_url()

        def _task(log_cb, prog_cb) -> Path:
            return download_svd_file(
                chip_model=chip,
                install_root=install_root,
                proxy_url=proxy,
                progress_cb=prog_cb,
                log_cb=log_cb,
            )

        def _done(dest: Path) -> None:
            self.dl_progress.setRange(0, 100)
            self.dl_progress.setValue(100)
            self.lbl_svd_status.setText(f"已保存：{dest}")
            self.ed_proj_svd.setText(str(dest))
            self._refresh_local_svd_inventory()

        self._start_worker(
            f"下载 {chip} SVD 寄存器定义",
            _task,
            _done,
            on_progress=self._on_download_progress,
            pass_emitters=True,
            disable_widgets=[self.btn_dl_svd, self.btn_dl_selected, self.btn_dl_pack],
        )

    def _filter_pack_list(self, category: str) -> None:
        self.cb_pack_family.clear()
        for key, meta in KEIL_PACK_REPOS.items():
            if category == "全部" or meta.get("category") == category:
                label = f"{key} — {meta.get('desc', '')}"
                self.cb_pack_family.addItem(label, userData=key)

    def _populate_keil_installations(self, installations: list[KeilInstallation]) -> None:
        self.keil_installations = list(installations)
        self.cb_keil_instance.blockSignals(True)
        self.cb_keil_instance.clear()
        if not self.keil_installations:
            self.cb_keil_instance.addItem("未探测到本机 Keil（可仅下载 .pack 或手动选目录）", userData=None)
        else:
            for inst in self.keil_installations:
                self.cb_keil_instance.addItem(inst.display_label, userData=inst)
        self.cb_keil_instance.blockSignals(False)
        self._on_keil_instance_changed(self.cb_keil_instance.currentIndex())

    def _selected_keil_installation(self) -> Optional[KeilInstallation]:
        data = self.cb_keil_instance.currentData()
        return data if isinstance(data, KeilInstallation) else None

    def _on_keil_instance_changed(self, _index: int) -> None:
        inst = self._selected_keil_installation()
        if inst is None:
            self.lbl_keil_target_detail.setStyleSheet("color: #57606A;")
            self.lbl_keil_target_detail.setText("未选中 Keil 实例：可取消下方勾选仅下载 .pack，或点击“选目录...”指定 MDK-ARM。")
            self.lbl_keil_installed_packs.setText("未选中 Keil 实例")
            return
        if not inst.supports_arm_pack:
            self.lbl_keil_target_detail.setStyleSheet("color: #CF222E;")
            self.lbl_keil_target_detail.setText(
                f"{inst.product_type} ({inst.root_dir}) 仅用于 8051/251/166，不支持安装 ARM CMSIS .pack；"
                "如需配置到 Keil 请切换到 MDK-ARM 实例，或取消勾选仅下载离线包。"
            )
            self.lbl_keil_installed_packs.setText("非 ARM 工具链，无 CMSIS Packs 目录")
            return
        self.lbl_keil_target_detail.setStyleSheet("color: #1A7F37;")
        installer_info = inst.cpackget_exe or inst.pack_unzip_exe or "未检测到 cpackget/PackUnzip（需手动双击导入）"
        self.lbl_keil_target_detail.setText(f"Packs 目录：{inst.rte_path} | 安装器：{installer_info}")
        installed = list_installed_keil_packs(inst.rte_path)
        if installed:
            preview = "；".join(installed[:6])
            if len(installed) > 6:
                preview += f" 等共 {len(installed)} 个"
            self.lbl_keil_installed_packs.setText(f"共 {len(installed)} 个：{preview}")
        else:
            self.lbl_keil_installed_packs.setText("该 Packs 目录暂未检测到已安装的 CMSIS Pack")

    def _rescan_keil_instances_action(self) -> None:
        def _done(items: list[KeilInstallation]) -> None:
            self._populate_keil_installations(items)
            self.append_log(f"Keil 多实例探测完成：共发现 {len(items)} 个实例。")
            for it in items:
                self.append_log(f"  - {it.display_label}")

        self._start_worker("探测本机所有 Keil 实例", detect_keil_installations, _done)

    def _browse_keil_directory_action(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择 Keil 安装根目录（含 TOOLS.INI / UV4）", self._safe_dialog_dir())
        if not chosen:
            return
        found = inspect_keil_directory(chosen, source="Manual")
        if not found:
            QMessageBox.warning(self, "未识别到 Keil", f"在 {chosen} 中未找到 TOOLS.INI / ARM / C51 / C251 目录结构。")
            return
        existing_keys = {(os.path.normcase(x.root_dir), x.product_type) for x in self.keil_installations}
        merged = list(self.keil_installations)
        for item in found:
            k = (os.path.normcase(item.root_dir), item.product_type)
            if k not in existing_keys:
                merged.insert(0, item)
                existing_keys.add(k)
        self._populate_keil_installations(merged)
        self.append_log(f"已手动添加 Keil 目录：{chosen}（识别 {len(found)} 个产品）")

    def _download_keil_pack_action(self) -> None:
        family = self.cb_pack_family.currentData()
        if not family:
            return
        install_root = self.ed_install_root.text().strip() or self._default_tools_root
        install_to_keil = self.chk_install_to_keil.isChecked()
        keil_inst = self._selected_keil_installation()
        if install_to_keil:
            if keil_inst is None:
                QMessageBox.warning(
                    self,
                    "未选中 Keil MDK-ARM",
                    "已勾选“自动配置到 Keil”，但当前未选中可用 MDK-ARM 实例。\n"
                    "请先点击“重新探测”/“选目录...”，或取消勾选以仅下载 .pack 离线包。",
                )
                return
            if not keil_inst.supports_arm_pack:
                QMessageBox.warning(
                    self,
                    "Keil 类型不匹配",
                    f"当前选中的是 {keil_inst.product_type} ({keil_inst.root_dir})，不支持安装 ARM .pack。\n"
                    "请切换为 MDK-ARM 实例，或取消勾选以仅下载离线包。",
                )
                return

        proxy = self._current_proxy_url()

        def _task(log_cb, prog_cb):
            return download_and_install_keil_pack(
                pack_family=family,
                install_root=install_root,
                proxy_url=proxy,
                progress_cb=prog_cb,
                log_cb=log_cb,
                install_to_keil=install_to_keil,
                keil_install=keil_inst,
            )

        def _done(res) -> None:
            pack_path, msg = res
            self.dl_progress.setRange(0, 100)
            self.dl_progress.setValue(100)
            QMessageBox.information(self, "Keil Pack 完成", f"包路径：{pack_path}\n\n{msg}")

        action_label = f"下载并配置 {family} 到 Keil" if install_to_keil else f"仅下载离线包 {family}"
        self._start_worker(
            action_label,
            _task,
            _done,
            on_progress=self._on_download_progress,
            pass_emitters=True,
            disable_widgets=[self.btn_dl_pack, self.btn_dl_selected, self.btn_dl_svd],
        )

    def _install_local_pack_action(self) -> None:
        keil_inst = self._selected_keil_installation()
        if keil_inst is None or not keil_inst.supports_arm_pack:
            QMessageBox.warning(self, "提示", "请先在上方下拉框选择一个支持 ARM Pack 的 Keil MDK-ARM 实例。")
            return
        packs_dir = Path(self.ed_install_root.text().strip() or self._default_tools_root) / "packs"
        start_dir = self._safe_dialog_dir(str(packs_dir))
        pack_file, _ = QFileDialog.getOpenFileName(self, "选择本地 .pack 离线包", start_dir, "CMSIS Pack (*.pack)")
        if not pack_file:
            return

        def _done(msg: str) -> None:
            QMessageBox.information(self, "配置到 Keil 完成", f"目标 Keil：{keil_inst.display_label}\n\n{msg}")

        self._start_worker(
            f"将 {Path(pack_file).name} 配置到 Keil",
            lambda log_cb, _prog: install_keil_pack_to_keil(
                pack_path=pack_file,
                keil_install=keil_inst,
                log_cb=log_cb,
            ),
            _done,
            pass_emitters=True,
            disable_widgets=[self.btn_install_local_pack],
        )

    # ------------------------------------------------------------------
    # 页 4：VS Code 体感配置、快捷键与战队预设
    # ------------------------------------------------------------------
    def _build_page_vscode_config(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        title = QLabel("VS Code 体感配置、Keil 快捷键与战队预设")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        layout.addWidget(title)

        # 路径配置
        path_box = QGroupBox("核心工具路径（自动从体检结果填充，供全局配置与团队 ${config:...} 解耦共享）")
        pform = QFormLayout(path_box)
        self.ed_cfg_clangd = QLineEdit()
        self.ed_cfg_ninja = QLineEdit()
        self.ed_cfg_openocd = QLineEdit()
        self.ed_cfg_arm_bin = QLineEdit()
        self.ed_cfg_segger_embuild = QLineEdit()
        self.ed_cfg_segger_embuild.setPlaceholderText("可选：用于 HPM SES 工程 ${config:embedded.seggerEmBuildPath}")
        self.ed_cfg_riscv_gdb = QLineEdit()
        self.ed_cfg_riscv_gdb.setPlaceholderText("可选：用于 HPM 调试 ${config:embedded.riscvGdbPath}")
        self.ed_cfg_default_svd = QLineEdit()
        self.ed_cfg_default_svd.setPlaceholderText("可选：用于团队共享模式 ${config:embedded.defaultSvdPath}")
        for ed in (
            self.ed_cfg_clangd,
            self.ed_cfg_ninja,
            self.ed_cfg_openocd,
            self.ed_cfg_arm_bin,
            self.ed_cfg_segger_embuild,
            self.ed_cfg_riscv_gdb,
            self.ed_cfg_default_svd,
        ):
            ed.textChanged.connect(self._refresh_vscode_config_preview)
        pform.addRow("clangd.path：", self.ed_cfg_clangd)
        pform.addRow("CMAKE_MAKE_PROGRAM (ninja)：", self.ed_cfg_ninja)
        pform.addRow("cortex-debug.openocdPath：", self.ed_cfg_openocd)
        pform.addRow("arm-none-eabi bin 目录：", self.ed_cfg_arm_bin)
        pform.addRow("embedded.seggerEmBuildPath：", self.ed_cfg_segger_embuild)
        pform.addRow("embedded.riscvGdbPath：", self.ed_cfg_riscv_gdb)
        pform.addRow("embedded.defaultSvdPath：", self.ed_cfg_default_svd)
        layout.addWidget(path_box)

        # 勾选配置项 + 右侧实时变更预览
        cfg_split = QHBoxLayout()

        opts_box = QGroupBox("全局 settings.json 体感配置（每项附实际效果与当前状态，严格保留无关字段）")
        opts_layout = QVBoxLayout(opts_box)
        opts_layout.setSpacing(6)

        self._opt_checkboxes: dict[str, QCheckBox] = {}
        self._opt_status_labels: dict[str, QLabel] = {}
        for field_name, heading, effect_desc in SETTINGS_OPTION_META:
            row_box = QWidget()
            row_v = QVBoxLayout(row_box)
            row_v.setContentsMargins(0, 0, 0, 2)
            row_v.setSpacing(1)

            top_h = QHBoxLayout()
            chk = QCheckBox(heading)
            chk.setChecked(True)
            chk.stateChanged.connect(self._refresh_vscode_config_preview)
            lbl_st = QLabel("检测中")
            lbl_st.setStyleSheet("font-size: 8.5pt; color: #57606A;")
            top_h.addWidget(chk, stretch=1)
            top_h.addWidget(lbl_st)

            lbl_eff = QLabel(effect_desc)
            lbl_eff.setStyleSheet("color: #57606A; padding-left: 20px; font-size: 8.5pt;")
            lbl_eff.setWordWrap(True)

            row_v.addLayout(top_h)
            row_v.addWidget(lbl_eff)
            opts_layout.addWidget(row_box)
            self._opt_checkboxes[field_name] = chk
            self._opt_status_labels[field_name] = lbl_st

        # 保持原有属性别名兼容
        self.chk_opt_clangd = self._opt_checkboxes["apply_clangd"]
        self.chk_opt_cmake = self._opt_checkboxes["apply_cmake_ninja"]
        self.chk_opt_debug = self._opt_checkboxes["apply_cortex_debug"]
        self.chk_opt_icon = self._opt_checkboxes["apply_material_icon_fix"]
        self.chk_opt_enc = self._opt_checkboxes["apply_disable_auto_guess_encoding"]
        self.chk_opt_smooth = self._opt_checkboxes["apply_smooth_ui"]
        self.chk_opt_bracket = self._opt_checkboxes["apply_bracket_color"]
        self.chk_opt_sticky = self._opt_checkboxes["apply_sticky_scroll"]
        self.chk_opt_inlay = self._opt_checkboxes["apply_inlay_hints_on_hold"]
        self.chk_opt_hide_cmake_launch = self._opt_checkboxes["apply_hide_cmake_launch_buttons"]
        self.chk_opt_embedded_vars = self._opt_checkboxes["apply_embedded_path_vars"]

        btn_row = QHBoxLayout()
        btn_apply_settings = QPushButton("应用勾选配置到全局 settings.json（自动备份）")
        btn_apply_settings.setObjectName("PrimaryBtn")
        btn_apply_settings.clicked.connect(self._apply_vscode_settings_action)
        btn_refresh_preview = QPushButton("刷新现状与预览")
        btn_refresh_preview.clicked.connect(self._refresh_vscode_config_preview)
        btn_row.addWidget(btn_apply_settings)
        btn_row.addWidget(btn_refresh_preview)
        btn_row.addStretch()
        opts_layout.addLayout(btn_row)
        cfg_split.addWidget(opts_box, stretch=3)

        preview_box = QGroupBox("应用前变更预览（点击应用前看清会改哪些键）")
        preview_layout = QVBoxLayout(preview_box)
        self.txt_settings_preview = QPlainTextEdit()
        self.txt_settings_preview.setReadOnly(True)
        self.txt_settings_preview.setStyleSheet(
            "font-family: 'Consolas', 'Cascadia Mono', monospace; font-size: 8.5pt; background-color: #FAFBFD;"
        )
        preview_layout.addWidget(self.txt_settings_preview)
        cfg_split.addWidget(preview_box, stretch=2)
        layout.addLayout(cfg_split)

        # 快捷键 + 战队预设
        bottom = QHBoxLayout()

        kb_box = QGroupBox("Keil 肌肉记忆快捷键（keybindings.json，不覆盖冲突）")
        kb_layout = QFormLayout(kb_box)
        kb_effect = QLabel("效果：延续 Keil 操作习惯，按 F7 一键编译、按 F8 自动编译并通过所选下载器烧录复位。")
        kb_effect.setStyleSheet("color: #57606A;")
        kb_effect.setWordWrap(True)
        self.lbl_kb_status = QLabel("当前绑定状态：待检测")
        self.lbl_kb_status.setWordWrap(True)
        self.cb_keil_probe = QComboBox()
        self.cb_keil_probe.addItems(["DAP-Link", "ST-Link"])
        btn_bind_keys = QPushButton("一键绑定 F7 编译 / F8 编译并烧录")
        btn_bind_keys.setObjectName("PrimaryBtn")
        btn_bind_keys.clicked.connect(self._apply_keybindings_action)
        kb_layout.addRow(kb_effect)
        kb_layout.addRow("当前状态：", self.lbl_kb_status)
        kb_layout.addRow("F8 默认下载器：", self.cb_keil_probe)
        kb_layout.addRow("", btn_bind_keys)
        bottom.addWidget(kb_box, stretch=1)

        preset_box = QGroupBox("战队标准预设（导入 / 导出 .json）")
        preset_layout = QVBoxLayout(preset_box)
        self.ed_preset_name = QLineEdit("STM32-Team-Standard")
        preset_row = QHBoxLayout()
        btn_export_preset = QPushButton("导出战队预设 (.json)")
        btn_export_preset.clicked.connect(self._export_preset_action)
        btn_import_preset = QPushButton("导入战队预设 (.json)")
        btn_import_preset.clicked.connect(self._import_preset_action)
        preset_row.addWidget(btn_export_preset)
        preset_row.addWidget(btn_import_preset)
        preset_layout.addWidget(QLabel("预设名称："))
        preset_layout.addWidget(self.ed_preset_name)
        preset_layout.addLayout(preset_row)
        bottom.addWidget(preset_box, stretch=1)

        layout.addLayout(bottom)
        layout.addStretch()
        scroll.setWidget(page)
        return scroll

    def _collect_settings_options(self) -> SettingsOptions:
        return SettingsOptions(
            apply_clangd=self.chk_opt_clangd.isChecked(),
            apply_cmake_ninja=self.chk_opt_cmake.isChecked(),
            apply_cortex_debug=self.chk_opt_debug.isChecked(),
            apply_material_icon_fix=self.chk_opt_icon.isChecked(),
            apply_disable_auto_guess_encoding=self.chk_opt_enc.isChecked(),
            apply_smooth_ui=self.chk_opt_smooth.isChecked(),
            apply_bracket_color=self.chk_opt_bracket.isChecked(),
            apply_sticky_scroll=self.chk_opt_sticky.isChecked(),
            apply_inlay_hints_on_hold=self.chk_opt_inlay.isChecked(),
            apply_hide_cmake_launch_buttons=self.chk_opt_hide_cmake_launch.isChecked(),
            apply_embedded_path_vars=self.chk_opt_embedded_vars.isChecked(),
        )

    def _collect_path_hints(self) -> ToolchainPathHints:
        sdk = self._selected_hpm_sdk() or (self.hpm_sdks[0] if self.hpm_sdks else None)
        svd_val = self.ed_cfg_default_svd.text().strip()
        svd_dir = str(Path(svd_val).parent) if svd_val else str(Path(self.ed_install_root.text().strip() or self._default_tools_root) / "svd")
        return ToolchainPathHints(
            clangd_path=self.ed_cfg_clangd.text().strip(),
            ninja_path=self.ed_cfg_ninja.text().strip(),
            openocd_path=self.ed_cfg_openocd.text().strip(),
            arm_gcc_bin_dir=self.ed_cfg_arm_bin.text().strip(),
            segger_embuild_path=self.ed_cfg_segger_embuild.text().strip(),
            riscv_gdb_path=self.ed_cfg_riscv_gdb.text().strip(),
            default_svd_path=svd_val,
            svd_dir=svd_dir,
            hpm_openocd_path=sdk.openocd_exe if sdk else "",
            hpm_openocd_scripts_dir=sdk.openocd_scripts_dir if sdk else "",
        )

    def _refresh_vscode_config_preview(self) -> None:
        from core.env_scanner import detect_vscode

        vc = self.env_report.vscode if self.env_report else detect_vscode()
        hints = self._collect_path_hints()
        statuses = inspect_settings_status(vc.settings_json, hints)
        color_map = {"applied": "#1A7F37", "partial": "#9A6700", "unset": "#57606A"}
        for field_name, (st, label) in statuses.items():
            lbl = self._opt_status_labels.get(field_name)
            if lbl is not None:
                lbl.setStyleSheet(f"font-size: 8.5pt; font-weight: 600; color: {color_map.get(st, '#57606A')};")
                lbl.setText(f"[{label}]")

        preview_lines = preview_settings_changes(vc.settings_json, self._collect_settings_options(), hints)
        self.txt_settings_preview.setPlainText("\n".join(preview_lines))

        kb_st = inspect_keybindings_status(vc.keybindings_json)
        self.lbl_kb_status.setText(f"{kb_st.get('f7', '')}  |  {kb_st.get('f8', '')}")

    def _apply_vscode_settings_action(self) -> None:
        from core.env_scanner import detect_vscode

        vc = self.env_report.vscode if self.env_report else detect_vscode()
        opts = self._collect_settings_options()
        hints = self._collect_path_hints()
        try:
            snap_id, keys = apply_vscode_settings(vc.settings_json, opts, hints, self.backup_mgr)
            self.append_log(f"已更新 settings.json（快照 {snap_id}，更新 {len(keys)} 项：{', '.join(keys)}）")
            self._refresh_snapshots_table()
            self._refresh_vscode_config_preview()
            QMessageBox.information(
                self,
                "配置成功",
                f"已安全写入 {vc.settings_json}\n自动备份快照：{snap_id}\n更新键数：{len(keys)}（原无关字段已完整保留）",
            )
        except Exception as exc:
            self.append_log(f"[ERROR] 写入 settings.json 失败：{exc}")
            QMessageBox.warning(self, "写入失败", str(exc))

    def _apply_keybindings_action(self) -> None:
        from core.env_scanner import detect_vscode

        vc = self.env_report.vscode if self.env_report else detect_vscode()
        probe = "stlink" if self.cb_keil_probe.currentText() == "ST-Link" else "cmsis-dap"
        try:
            snap_id, applied, conflicts = apply_keil_keybindings(vc.keybindings_json, probe, self.backup_mgr)
            for msg in applied + conflicts:
                self.append_log(f"快捷键：{msg}")
            self._refresh_snapshots_table()
            self._refresh_vscode_config_preview()
            QMessageBox.information(
                self,
                "快捷键配置结果",
                f"快照：{snap_id}\n\n" + "\n".join(applied + conflicts),
            )
        except Exception as exc:
            self.append_log(f"[ERROR] 写入 keybindings.json 失败：{exc}")
            QMessageBox.warning(self, "写入失败", str(exc))

    def _export_preset_action(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "导出战队标准预设",
            str(self.app_dir / f"{self.ed_preset_name.text().strip() or 'team_preset'}.json"),
            "JSON (*.json)",
        )
        if not dest:
            return
        from dataclasses import asdict

        preset = TeamPreset(
            preset_name=self.ed_preset_name.text().strip() or "STM32-Team-Standard",
            tools_root=self.ed_install_root.text().strip() or self._default_tools_root,
            proxy_enabled=self.chk_proxy_enable.isChecked(),
            proxy_url=self.ed_proxy_url.text().strip(),
            probe_type="stlink" if self.cb_keil_probe.currentText() == "ST-Link" else "cmsis-dap",
            settings_options=asdict(self._collect_settings_options()),
        )
        export_team_preset(preset, dest)
        self.append_log(f"已导出战队预设：{dest}")
        QMessageBox.information(self, "导出成功", f"预设已保存至：\n{dest}")

    def _import_preset_action(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "导入战队标准预设", str(self.app_dir), "JSON (*.json)")
        if not src:
            return
        try:
            preset = import_team_preset(src)
            self.ed_preset_name.setText(preset.preset_name)
            self.ed_install_root.setText(preset.tools_root)
            self.chk_proxy_enable.setChecked(preset.proxy_enabled)
            self.ed_proxy_url.setText(preset.proxy_url)
            self.cb_keil_probe.setCurrentText("ST-Link" if preset.probe_type == "stlink" else "DAP-Link")

            opts = preset.settings_options
            for chk in self._opt_checkboxes.values():
                chk.blockSignals(True)
            try:
                self.chk_opt_clangd.setChecked(opts.get("apply_clangd", True))
                self.chk_opt_cmake.setChecked(opts.get("apply_cmake_ninja", True))
                self.chk_opt_debug.setChecked(opts.get("apply_cortex_debug", True))
                self.chk_opt_icon.setChecked(opts.get("apply_material_icon_fix", True))
                self.chk_opt_enc.setChecked(opts.get("apply_disable_auto_guess_encoding", True))
                self.chk_opt_smooth.setChecked(opts.get("apply_smooth_ui", True))
                self.chk_opt_bracket.setChecked(opts.get("apply_bracket_color", True))
                self.chk_opt_sticky.setChecked(opts.get("apply_sticky_scroll", True))
                self.chk_opt_inlay.setChecked(opts.get("apply_inlay_hints_on_hold", True))
                self.chk_opt_hide_cmake_launch.setChecked(opts.get("apply_hide_cmake_launch_buttons", True))
                self.chk_opt_embedded_vars.setChecked(opts.get("apply_embedded_path_vars", True))
            finally:
                for chk in self._opt_checkboxes.values():
                    chk.blockSignals(False)
            self._refresh_vscode_config_preview()

            self.append_log(f"已导入战队预设：{preset.preset_name}（{src}）")
            QMessageBox.information(
                self,
                "导入成功",
                f"已加载预设「{preset.preset_name}」到当前界面，点击对应“应用”按钮即可生效。",
            )
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    # ------------------------------------------------------------------
    # 页 5：工程配置与 Keil → CMake 迁移
    # ------------------------------------------------------------------
    def _build_page_project(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)

        title = QLabel("工程配置、内存审计、烧录急救与多平台迁移 (STM32 / HPM6750)")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        layout.addWidget(title)

        def _as_scroll(inner: QWidget) -> QScrollArea:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setWidget(inner)
            return sa

        tabs = QTabWidget()
        tabs.addTab(_as_scroll(self._build_subtab_cmake_config()), "CubeMX CMake 配置")
        tabs.addTab(_as_scroll(self._build_subtab_h7_audit()), "Flash/RAM 占用与 H7 审计")
        tabs.addTab(_as_scroll(self._build_subtab_firmware_flash()), "固件烧录与芯片急救")
        tabs.addTab(_as_scroll(self._build_subtab_hpm_vscode()), "HPM6750 先楫 (替代 SES)")
        tabs.addTab(_as_scroll(self._build_subtab_keil_migrate()), "旧 Keil (.uvprojx) 迁移")
        layout.addWidget(tabs)
        return page

    def _build_subtab_cmake_config(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        grid.setHorizontalSpacing(8)
        self.ed_proj_dir = QLineEdit()
        self.ed_proj_dir.setPlaceholderText("选择 CubeMX 生成的 CMake 工程根目录（含 CMakeLists.txt）")
        btn_pick_proj = QPushButton("浏览工程...")
        btn_pick_proj.clicked.connect(self._browse_cmake_project)

        self.ed_proj_name = QLineEdit()
        self.ed_proj_chip = QLineEdit()
        self.ed_proj_user_dirs = QLineEdit("User,App,BSP")
        self.cb_proj_probe = QComboBox()
        self.cb_proj_probe.addItems(["DAP-Link", "ST-Link"])
        self.ed_proj_svd = QLineEdit()
        self.ed_proj_svd.setPlaceholderText("可选，留空自动在工具库/Packs中匹配 .svd")

        self.ed_proj_monorepo = QLineEdit()
        self.ed_proj_monorepo.setPlaceholderText("可选：填上级多板总仓根目录则合并追加到总仓 .vscode/（留空=独立工程）")
        btn_pick_mono = QPushButton("选总仓...")
        btn_pick_mono.clicked.connect(self._browse_cmake_monorepo)

        grid.addWidget(QLabel("CMake 工程目录："), 0, 0)
        grid.addWidget(self.ed_proj_dir, 0, 1)
        grid.addWidget(btn_pick_proj, 0, 2)
        grid.addWidget(QLabel("总仓根目录(可选)："), 1, 0)
        grid.addWidget(self.ed_proj_monorepo, 1, 1)
        grid.addWidget(btn_pick_mono, 1, 2)
        grid.addWidget(QLabel("工程目标名："), 2, 0)
        grid.addWidget(self.ed_proj_name, 2, 1, 1, 2)
        grid.addWidget(QLabel("芯片型号："), 3, 0)
        grid.addWidget(self.ed_proj_chip, 3, 1, 1, 2)
        grid.addWidget(QLabel("自建源码目录："), 4, 0)
        grid.addWidget(self.ed_proj_user_dirs, 4, 1, 1, 2)
        grid.addWidget(QLabel("默认下载器："), 5, 0)
        grid.addWidget(self.cb_proj_probe, 5, 1, 1, 2)
        grid.addWidget(QLabel("SVD 路径："), 6, 0)
        grid.addWidget(self.ed_proj_svd, 6, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        self.chk_gen_cmake_inject = QCheckBox(
            "扫描自建目录 .c/.h 合并写入 CMakeLists.txt（效果：新增业务驱动文件自动参与编译，不用手改 CMake）"
        )
        self.chk_gen_clangd = QCheckBox(
            "生成 .clangd（效果：剔除 GCC 专用编译参数并屏蔽 Drivers/.* 官方库孤立头文件假红线）"
        )
        self.chk_gen_vscode = QCheckBox(
            "生成/合并 .vscode/settings.json + tasks.json + launch.json（效果：隐藏底栏误触运行按钮 + 清爽无回显编译摘要 + F5 liveWatch/SVD）"
        )
        self.chk_gen_portable = QCheckBox(
            "团队可共享模式（零盘符硬编码：使用 ${config:...} 读取本机 OpenOCD/SVD，适合提交 Git 全队共用）"
        )
        self.chk_gen_rtos = QCheckBox(
            "开启 FreeRTOS 线程视图 (\"rtos\": \"FreeRTOS\")（效果：F5 调试实时看所有任务状态与栈剩余水位，防栈溢出）"
        )
        self.chk_gen_rtt = QCheckBox(
            "开启 SEGGER RTT 高速日志 (rttConfig)（效果：通过 SWD 调试线输出毫秒级无阻塞日志，不占串口）"
        )
        for c in (self.chk_gen_cmake_inject, self.chk_gen_clangd, self.chk_gen_vscode, self.chk_gen_portable):
            c.setChecked(True)
            layout.addWidget(c)
        for c in (self.chk_gen_rtos, self.chk_gen_rtt):
            c.setChecked(False)
            layout.addWidget(c)

        btn_row = QHBoxLayout()
        btn_run_proj = QPushButton("一键执行 CubeMX CMake 工程配置")
        btn_run_proj.setObjectName("PrimaryBtn")
        btn_run_proj.clicked.connect(self._apply_cmake_project_config)
        btn_verify_proj = QPushButton("一键试编 + clangd 零红线验收")
        btn_verify_proj.clicked.connect(self._verify_cmake_project_action)
        btn_refresh_health = QPushButton("重新体检当前工程")
        btn_refresh_health.clicked.connect(self._refresh_project_health_table)
        btn_row.addWidget(btn_run_proj)
        btn_row.addWidget(btn_verify_proj)
        btn_row.addWidget(btn_refresh_health)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        health_box = QGroupBox("工程 6 项健康状态（只读扫描，直观查看缺哪项与对应影响）")
        h_lay = QVBoxLayout(health_box)
        self.tbl_proj_health = QTableWidget(0, 4)
        self.tbl_proj_health.setHorizontalHeaderLabels(["检查项", "状态", "现状", "影响与说明"])
        self.tbl_proj_health.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_proj_health.verticalHeader().setVisible(False)
        phdr = self.tbl_proj_health.horizontalHeader()
        phdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl_proj_health.setMinimumHeight(215)
        h_lay.addWidget(self.tbl_proj_health)
        layout.addWidget(health_box)

        # P1-6：共享库目录（如 robofusionlib）上下文一键切换
        slib_box = QGroupBox("Monorepo 平级共享库（如 robofusionlib）.clangd 上下文一键切换")
        slib_grid = QGridLayout(slib_box)
        self.ed_shared_lib_dir = QLineEdit()
        self.ed_shared_lib_dir.setPlaceholderText("选择共享库目录（如 E:/.../robofusionlib）")
        btn_pick_slib = QPushButton("选共享库...")
        btn_pick_slib.clicked.connect(self._browse_shared_lib_dir)

        self.ed_shared_db_dir = QLineEdit()
        self.ed_shared_db_dir.setPlaceholderText("选择目标板子 compile_commands.json 所在目录（如 .../rm2025_c_board/build/Debug 或 .../rm2025_hpm）")
        btn_pick_sdb = QPushButton("选编译库目录...")
        btn_pick_sdb.clicked.connect(self._browse_shared_db_dir)

        self.cb_shared_arch = QComboBox()
        self.cb_shared_arch.addItems(["ARM (STM32)", "RISC-V (HPM)"])
        btn_apply_shared = QPushButton("切换共享库上下文")
        btn_apply_shared.setObjectName("PrimaryBtn")
        btn_apply_shared.clicked.connect(self._apply_shared_lib_clangd_action)
        self.lbl_shared_lib_status = QLabel("当前指向：未选择共享库")
        self.lbl_shared_lib_status.setStyleSheet("color: #57606A;")

        slib_grid.addWidget(QLabel("共享库目录："), 0, 0)
        slib_grid.addWidget(self.ed_shared_lib_dir, 0, 1)
        slib_grid.addWidget(btn_pick_slib, 0, 2)
        slib_grid.addWidget(QLabel("参考编译库："), 1, 0)
        slib_grid.addWidget(self.ed_shared_db_dir, 1, 1)
        slib_grid.addWidget(btn_pick_sdb, 1, 2)
        slib_row = QHBoxLayout()
        slib_row.addWidget(QLabel("目标架构："))
        slib_row.addWidget(self.cb_shared_arch)
        slib_row.addWidget(btn_apply_shared)
        slib_row.addWidget(self.lbl_shared_lib_status, stretch=1)
        slib_grid.addLayout(slib_row, 2, 0, 1, 3)
        slib_grid.setColumnStretch(1, 1)
        layout.addWidget(slib_box)
        layout.addStretch()
        return w

    def _refresh_project_health_table(self) -> None:
        proj_dir = self.ed_proj_dir.text().strip()
        if not proj_dir or not Path(proj_dir).is_dir():
            return
        items: list[ProjectHealthItem] = inspect_project_health(proj_dir)
        st_map = {"ok": "正常", "warning": "注意", "missing": "缺失"}
        self.tbl_proj_health.setRowCount(len(items))
        for row, item in enumerate(items):
            self.tbl_proj_health.setItem(row, 0, QTableWidgetItem(item.name))
            it_st = QTableWidgetItem(st_map.get(item.status, item.status))
            _set_status_item(it_st, item.status)
            self.tbl_proj_health.setItem(row, 1, it_st)
            self.tbl_proj_health.setItem(row, 2, QTableWidgetItem(item.detail))
            self.tbl_proj_health.setItem(row, 3, QTableWidgetItem(item.impact))

    def _browse_cmake_project(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择 CubeMX CMake 工程目录", self._safe_dialog_dir(self.ed_proj_dir.text().strip()))
        if not chosen:
            return
        self.ed_proj_dir.setText(chosen)
        name, chip = detect_project_name_and_chip(chosen)
        self.ed_proj_name.setText(name)
        self.ed_proj_chip.setText(chip)

        search_roots = [Path(self.ed_install_root.text().strip() or self._default_tools_root) / "svd"]
        if self.env_report and self.env_report.keil.packs_dir:
            search_roots.append(Path(self.env_report.keil.packs_dir))
        svd = find_svd_for_chip(chip, search_roots)
        if svd:
            self.ed_proj_svd.setText(svd)
        has_rtos, has_rtt = detect_freertos_and_rtt(chosen)
        self.chk_gen_rtos.setChecked(has_rtos)
        self.chk_gen_rtt.setChecked(has_rtt)
        self._refresh_project_health_table()

    def _browse_cmake_monorepo(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择多板 Monorepo 总仓根目录", self._safe_dialog_dir(self.ed_proj_dir.text().strip()))
        if chosen:
            self.ed_proj_monorepo.setText(chosen)

    def _browse_shared_lib_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择共享库目录（如 robofusionlib）", self._safe_dialog_dir(self.ed_shared_lib_dir.text().strip()))
        if not chosen:
            return
        self.ed_shared_lib_dir.setText(chosen)
        cur = read_shared_lib_clangd_target(chosen)
        self.lbl_shared_lib_status.setText(f"当前指向：{cur or '尚未生成 .clangd'}")

    def _browse_shared_db_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择 compile_commands.json 所在目录", self._safe_dialog_dir(self.ed_shared_lib_dir.text().strip()))
        if chosen:
            self.ed_shared_db_dir.setText(chosen)

    def _apply_shared_lib_clangd_action(self) -> None:
        lib_dir = self.ed_shared_lib_dir.text().strip()
        db_dir = self.ed_shared_db_dir.text().strip()
        if not lib_dir or not db_dir:
            QMessageBox.information(self, "提示", "请先选择共享库目录和目标板子编译数据库目录。")
            return
        arch = "riscv" if self.cb_shared_arch.currentIndex() == 1 else "arm"
        try:
            res = configure_shared_lib_clangd(lib_dir, db_dir, arch=arch, backup_mgr=self.backup_mgr)
            self.lbl_shared_lib_status.setText(f"当前指向：{res['compilation_database']} ({arch.upper()})")
            self.append_log(f"共享库上下文已切换：{res['clangd_path']} -> {res['compilation_database']}")
            self._refresh_snapshots_table()
            QMessageBox.information(
                self,
                "切换完成",
                f"已更新共享库 .clangd：\n{res['clangd_path']}\n\n指向：{res['compilation_database']}\n"
                "提示：在 VS Code 中执行一次「clangd: Restart language server」即可按新板子上下文跳转。",
            )
        except Exception as exc:
            QMessageBox.warning(self, "切换失败", str(exc))

    def _verify_cmake_project_action(self) -> None:
        proj_dir = self.ed_proj_dir.text().strip()
        if not proj_dir or not Path(proj_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的 CubeMX CMake 工程目录。")
            return
        clangd_exe = self.ed_cfg_clangd.text().strip()

        def _done(res: ProjectVerifyResult) -> None:
            status_tag = "全部通过" if res.ok else "存在未通过项"
            files_txt = ", ".join(res.clangd_checked_files) or "无"
            msg = (
                f"验收结果：{status_tag}\n\n"
                f"1. 编译：{res.build_summary}\n"
                f"2. clangd 抽检（{files_txt}）："
                f"{'0 errors（零红线）' if res.clangd_ok else f'{res.clangd_error_count} 个错误'}\n\n"
                f"clangd 详情：\n{res.clangd_output}"
            )
            self.append_log(f"一键验收 [{status_tag}]：{res.build_summary} | clangd={res.clangd_error_count} errors")
            if res.build_output and not res.build_ok:
                self.append_log(res.build_output[-1500:])
            QMessageBox.information(self, "试编与 clangd 验收结果", msg)

        extra_dirs: list[str] = []
        if self.ed_cfg_arm_bin.text().strip():
            extra_dirs.append(self.ed_cfg_arm_bin.text().strip())
        if self.ed_cfg_ninja.text().strip():
            extra_dirs.append(str(Path(self.ed_cfg_ninja.text().strip()).parent))
        if self.env_report:
            for t in self.env_report.tools:
                if t.active_path and t.name in ("cmake", "ninja", "arm-none-eabi-gcc"):
                    extra_dirs.append(str(Path(t.active_path).parent))

        self._start_worker(
            "一键试编 + clangd 零红线验收",
            lambda: verify_project_build_and_clangd(proj_dir, clangd_path=clangd_exe, extra_path_dirs=extra_dirs),
            _done,
        )

    def _apply_cmake_project_config(self) -> None:
        proj_dir = self.ed_proj_dir.text().strip()
        if not proj_dir or not Path(proj_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的 CubeMX CMake 工程目录。")
            return

        name = self.ed_proj_name.text().strip() or detect_project_name_and_chip(proj_dir)[0]
        chip = self.ed_proj_chip.text().strip() or detect_project_name_and_chip(proj_dir)[1]
        user_dirs = tuple(x.strip() for x in self.ed_proj_user_dirs.text().split(",") if x.strip())
        probe = "stlink" if self.cb_proj_probe.currentText() == "ST-Link" else "cmsis-dap"
        ocd = self.ed_cfg_openocd.text().strip() or self.ed_handshake_ocd.text().strip()
        svd = self.ed_proj_svd.text().strip()
        mono_root = self.ed_proj_monorepo.text().strip() or None
        portable = self.chk_gen_portable.isChecked()

        summary_lines: list[str] = []
        try:
            if self.chk_gen_cmake_inject.isChecked():
                srcs, incs = scan_user_sources(proj_dir, user_dirs=user_dirs)
                res = inject_cmake_lists(
                    Path(proj_dir) / "CMakeLists.txt",
                    srcs,
                    incs,
                    backup_mgr=self.backup_mgr,
                )
                summary_lines.append(
                    f"CMakeLists.txt：扫描 {len(srcs)} 个源文件 / {len(incs)} 个头文件目录，"
                    f"新增 {len(res['added_sources'])} 源码、{len(res['added_includes'])} 包含目录。"
                )

            if self.chk_gen_clangd.isChecked():
                p = generate_clangd_for_cmake(proj_dir, backup_mgr=self.backup_mgr)
                summary_lines.append(f"已生成 .clangd：{p}")

            if self.chk_gen_vscode.isChecked():
                s_path = generate_stm32_workspace_settings(
                    project_dir=proj_dir,
                    ninja_path=self.ed_cfg_ninja.text().strip(),
                    openocd_path=ocd,
                    arm_gcc_bin_dir=self.ed_cfg_arm_bin.text().strip(),
                    workspace_root=mono_root,
                    portable_mode=portable,
                    backup_mgr=self.backup_mgr,
                )
                t_path, l_path = generate_vscode_tasks_and_launch(
                    project_dir=proj_dir,
                    project_name=name,
                    openocd_path=ocd,
                    target_cfg=guess_openocd_target(chip),
                    probe_type=probe,
                    svd_path=svd,
                    enable_rtos=self.chk_gen_rtos.isChecked(),
                    enable_rtt=self.chk_gen_rtt.isChecked(),
                    workspace_root=mono_root,
                    portable_mode=portable,
                    backup_mgr=self.backup_mgr,
                )
                extra_flags = []
                if mono_root:
                    extra_flags.append("Monorepo追加合并")
                if portable:
                    extra_flags.append("零硬编码团队模式")
                if self.chk_gen_rtos.isChecked():
                    extra_flags.append("FreeRTOS视图")
                if self.chk_gen_rtt.isChecked():
                    extra_flags.append("SEGGER RTT")
                flag_txt = f"（{' + '.join(extra_flags)}）" if extra_flags else ""
                summary_lines.append(
                    f"已写入配置：{s_path.parent} -> {s_path.name}, {t_path.name}, {l_path.name}{flag_txt}"
                )

            for line in summary_lines:
                self.append_log(line)
            if portable:
                summary_lines.append(
                    "\n[提示] 已启用团队零硬编码模式：请确认本机已在第 4 页「体感配置与预设」写入 cortex-debug.openocdPath / embedded.* 全局路径变量。"
                )
            self._refresh_snapshots_table()
            self._refresh_project_health_table()
            QMessageBox.information(self, "配置完成", "\n".join(summary_lines))
        except Exception as exc:
            self.append_log(f"[ERROR] 工程配置失败：{exc}")
            QMessageBox.warning(self, "配置失败", str(exc))

    def _build_subtab_h7_audit(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        ld_box = QGroupBox("1. STM32H7 链接脚本 (.ld) `.ram_d2` 段体检与修补")
        ld_grid = QGridLayout(ld_box)
        h7_why = QLabel(
            "为什么要补 .ram_d2？STM32H7 默认把变量放在 DTCMRAM (0x2000xxxx)，而 DMA1/DMA2 硬件上无法访问 DTCMRAM，"
            "直接发 DMA 会失败或数据错乱；补入 .ram_d2 后给 DMA 缓冲加上 __attribute__((section(\".ram_d2\"))) 即可正常传输。"
        )
        h7_why.setStyleSheet("color: #57606A;")
        h7_why.setWordWrap(True)
        self.ed_h7_ld = QLineEdit()
        self.ed_h7_ld.setPlaceholderText("选择 STM32H7xx_FLASH.ld")
        btn_pick_ld = QPushButton("选择 .ld...")
        btn_pick_ld.clicked.connect(self._browse_h7_ld)
        btn_check_ld = QPushButton("体检 .ld")
        btn_check_ld.clicked.connect(self._check_h7_ld_action)
        btn_patch_ld = QPushButton("一键补入 .ram_d2 段")
        btn_patch_ld.setObjectName("PrimaryBtn")
        btn_patch_ld.clicked.connect(self._patch_h7_ld_action)
        self.lbl_h7_ld_status = QLabel("尚未体检")
        self.lbl_h7_ld_status.setWordWrap(True)

        ld_grid.addWidget(h7_why, 0, 0, 1, 5)
        ld_grid.addWidget(QLabel("链接脚本："), 1, 0)
        ld_grid.addWidget(self.ed_h7_ld, 1, 1)
        ld_grid.addWidget(btn_pick_ld, 1, 2)
        ld_grid.addWidget(btn_check_ld, 1, 3)
        ld_grid.addWidget(btn_patch_ld, 1, 4)
        ld_grid.addWidget(self.lbl_h7_ld_status, 2, 0, 1, 5)
        ld_grid.setColumnStretch(1, 1)
        layout.addWidget(ld_box)

        elf_box = QGroupBox("2. ELF 内存占用分析（Flash / RAM 进度 + Top 25 大符号排行 + H7 DTCMRAM DMA 审计，兼容 ARM & RISC-V）")
        elf_layout = QVBoxLayout(elf_box)
        elf_row = QHBoxLayout()
        self.ed_h7_elf = QLineEdit()
        self.ed_h7_elf.setPlaceholderText("选择 build/Debug/*.elf 或 HPM build/output/*.elf")
        btn_pick_elf = QPushButton("选择 .elf...")
        btn_pick_elf.clicked.connect(self._browse_h7_elf)
        btn_audit_elf = QPushButton("分析内存占用与 DMA 风险")
        btn_audit_elf.setObjectName("PrimaryBtn")
        btn_audit_elf.clicked.connect(self._audit_elf_action)
        elf_row.addWidget(QLabel("ELF 文件："))
        elf_row.addWidget(self.ed_h7_elf, stretch=1)
        elf_row.addWidget(btn_pick_elf)
        elf_row.addWidget(btn_audit_elf)
        self.cb_elf_filter = QComboBox()
        self.cb_elf_filter.addItems(["全部符号", "仅 RAM (BSS/DATA)", "仅 FLASH (代码/只读)"])
        self.cb_elf_filter.currentIndexChanged.connect(self._render_filtered_elf_top)
        btn_export_elf = QPushButton("导出内存报告 (.md)")
        btn_export_elf.clicked.connect(self._export_elf_memory_report)
        elf_row.addWidget(self.cb_elf_filter)
        elf_row.addWidget(btn_export_elf)
        elf_layout.addLayout(elf_row)

        self.lbl_elf_summary = QLabel("等待选择 .elf 并解析（自动识别同目录 .ld 容量上限并生成占用率进度条）。")
        self.lbl_elf_summary.setWordWrap(True)
        elf_layout.addWidget(self.lbl_elf_summary)

        # 动态存储区进度条容器
        self.mem_bars_widget = QWidget()
        self.mem_bars_layout = QGridLayout(self.mem_bars_widget)
        self.mem_bars_layout.setContentsMargins(0, 2, 0, 2)
        self.mem_bars_layout.setSpacing(6)
        elf_layout.addWidget(self.mem_bars_widget)

        # 双表格：左 Top 25 最大符号排行，右 H7 DMA 风险审计
        elf_tables_row = QHBoxLayout()

        self.tbl_elf_top = QTableWidget(0, 4)
        self.tbl_elf_top.setMinimumHeight(260)
        self.tbl_elf_top.setHorizontalHeaderLabels(["Top 25 符号", "类型", "归属区 / 地址", "大小"])
        self.tbl_elf_top.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_elf_top.verticalHeader().setVisible(False)
        thdr = self.tbl_elf_top.horizontalHeader()
        thdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        thdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        thdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        thdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        elf_tables_row.addWidget(self.tbl_elf_top, stretch=1)

        self.tbl_elf_risks = QTableWidget(0, 5)
        self.tbl_elf_risks.setMinimumHeight(260)
        self.tbl_elf_risks.setHorizontalHeaderLabels(["H7风险", "符号名", "地址", "大小(B)", "区域与说明"])
        self.tbl_elf_risks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_elf_risks.verticalHeader().setVisible(False)
        hdr = self.tbl_elf_risks.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        elf_tables_row.addWidget(self.tbl_elf_risks, stretch=1)

        elf_layout.addLayout(elf_tables_row, stretch=1)
        layout.addWidget(elf_box, stretch=1)
        return w

    def _browse_h7_ld(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 STM32H7 链接脚本", self._safe_dialog_dir(self.ed_h7_ld.text().strip()), "Linker Script (*.ld)")
        if chosen:
            self.ed_h7_ld.setText(chosen)
            self._check_h7_ld_action()

    def _check_h7_ld_action(self) -> None:
        ld = self.ed_h7_ld.text().strip()
        if not ld:
            return
        res = inspect_h7_linker_script(ld)
        color = "#1A7F37" if res.has_ram_d2_section else ("#CF222E" if res.is_h7 else "#57606A")
        self.lbl_h7_ld_status.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.lbl_h7_ld_status.setText(res.message)
        self.append_log(f"H7 .ld 体检：{res.message}")

    def _patch_h7_ld_action(self) -> None:
        ld = self.ed_h7_ld.text().strip()
        if not ld:
            return
        ok, msg = patch_h7_linker_script(ld, backup_mgr=self.backup_mgr)
        self.append_log(f"H7 .ld 修补：{msg}")
        self._check_h7_ld_action()
        self._refresh_snapshots_table()
        QMessageBox.information(self, "修补结果", msg)

    def _browse_h7_elf(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 ELF 文件", self._safe_dialog_dir(self.ed_h7_elf.text().strip()), "ELF (*.elf)")
        if chosen:
            self.ed_h7_elf.setText(chosen)

    def _resolve_nm_and_size_for_elf(self, elf_path: str) -> tuple[str, str]:
        """根据 ELF 路径与架构自动挑选 arm-none-eabi-nm 或 riscv32-unknown-elf-nm。"""
        # 检测 ELF e_machine 字段（偏移 18 字节，小端 uint16：0x28=ARM, 0xF3=RISC-V）
        is_riscv = False
        try:
            head = Path(elf_path).read_bytes()[:24]
            if len(head) >= 20 and head[:4] == b"\x7fELF":
                e_machine = int.from_bytes(head[18:20], "little")
                is_riscv = e_machine == 0xF3
        except OSError:
            pass

        if is_riscv and self.hpm_sdks:
            for sdk in self.hpm_sdks:
                if sdk.nm_exe and Path(sdk.nm_exe).is_file():
                    return sdk.nm_exe, sdk.size_exe

        gcc_bin = self.ed_cfg_arm_bin.text().strip()
        if gcc_bin:
            nm = Path(gcc_bin) / "arm-none-eabi-nm.exe"
            sz = Path(gcc_bin) / "arm-none-eabi-size.exe"
            if nm.is_file():
                return str(nm), str(sz) if sz.is_file() else ""
        return "", ""

    def _render_memory_region_bars(self, report: ElfMemoryReport) -> None:
        while self.mem_bars_layout.count():
            item = self.mem_bars_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for idx, reg in enumerate(report.regions[:6]):
            row = idx // 2
            col = (idx % 2) * 2
            lbl = QLabel(f"{reg.name} ({reg.used / 1024.0:.1f} / {reg.length / 1024.0:.0f} KB)")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(round(reg.pct)))
            bar.setFormat(f"{reg.pct:.1f}%")
            if reg.pct >= 90.0:
                bar.setStyleSheet("QProgressBar::chunk { background-color: #CF222E; }")
            elif reg.pct >= 80.0:
                bar.setStyleSheet("QProgressBar::chunk { background-color: #BF8700; }")
            else:
                bar.setStyleSheet("QProgressBar::chunk { background-color: #1A7F37; }")
            self.mem_bars_layout.addWidget(lbl, row, col)
            self.mem_bars_layout.addWidget(bar, row, col + 1)

    def _render_filtered_elf_top(self) -> None:
        rep = self._last_elf_report
        if rep is None:
            return
        mode = self.cb_elf_filter.currentIndex()
        syms = rep.top_symbols
        if mode == 1:
            # 严格排除 RODATA / FLASH，避免只读常量因含子串 "DATA" 被误判为 RAM 占用
            syms = [
                s
                for s in syms
                if "RODATA" not in s.kind.upper()
                and "FLASH" not in s.region.upper()
                and (
                    any(k in s.kind.upper() for k in ("BSS", "(DATA)", "COMMON"))
                    or "RAM" in s.region.upper()
                )
            ]
        elif mode == 2:
            syms = [
                s
                for s in syms
                if any(k in s.kind.upper() for k in ("RODATA", "TEXT", "代码", "常量", "只读"))
                or "FLASH" in s.region.upper()
            ]
        self.tbl_elf_top.setRowCount(len(syms))
        for idx, sym in enumerate(syms):
            self.tbl_elf_top.setItem(idx, 0, QTableWidgetItem(sym.name))
            self.tbl_elf_top.setItem(idx, 1, QTableWidgetItem(sym.kind))
            self.tbl_elf_top.setItem(idx, 2, QTableWidgetItem(f"{sym.region} @ 0x{sym.address:08X}"))
            sz_txt = f"{sym.size / 1024.0:.2f} KB" if sym.size >= 1024 else f"{sym.size} B"
            self.tbl_elf_top.setItem(idx, 3, QTableWidgetItem(sz_txt))

    def _export_elf_memory_report(self) -> None:
        rep = self._last_elf_report
        if rep is None:
            QMessageBox.information(self, "提示", "请先分析一个 .elf 文件。")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "导出 ELF 内存占用报告",
            str(self.app_dir / f"elf_memory_{Path(rep.elf_path).stem}.md"),
            "Markdown (*.md)",
        )
        if not dest:
            return
        lines = [
            f"# ELF 内存占用报告 — `{Path(rep.elf_path).name}`",
            "",
            f"- 架构：`{rep.arch}`",
            f"- 汇总：{rep.summary}",
            "",
            "## Top 符号占用排行",
            "| 排名 | 符号名 | 类型 | 区域 / 地址 | 大小 |",
            "|---|---|---|---|---|",
        ]
        for idx, sym in enumerate(rep.top_symbols, start=1):
            sz_txt = f"{sym.size / 1024.0:.2f} KB" if sym.size >= 1024 else f"{sym.size} B"
            lines.append(f"| {idx} | `{sym.name}` | {sym.kind} | {sym.region} `0x{sym.address:08X}` | {sz_txt} |")
        Path(dest).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.append_log(f"已导出 ELF 内存报告：{dest}")
        QMessageBox.information(self, "导出成功", f"已保存至：\n{dest}")

    def _audit_elf_action(self) -> None:
        elf = self.ed_h7_elf.text().strip()
        if not elf:
            return
        nm_path, size_path = self._resolve_nm_and_size_for_elf(elf)
        if not nm_path or not Path(nm_path).is_file():
            QMessageBox.warning(self, "提示", "未找到对应架构的 nm 工具（arm-none-eabi-nm 或 riscv32-unknown-elf-nm）。")
            return
        ld_hint = self.ed_h7_ld.text().strip()

        def _task():
            mem_rep = analyze_elf_memory_usage(elf, nm_path=nm_path, size_path=size_path, ld_path=ld_hint)
            dma_res = analyze_elf_dma_risks(elf, nm_path) if mem_rep.arch == "ARM" else None
            return mem_rep, dma_res

        def _done(payload) -> None:
            mem_rep, res = payload
            self._last_elf_report = mem_rep
            self._render_memory_region_bars(mem_rep)
            self._render_filtered_elf_top()

            if res is not None:
                self.lbl_elf_summary.setText(f"{mem_rep.summary}\n{res.summary}\n{res.advice}")
                all_rows = res.dtcm_risks + res.ram_d2_buffers
                self.tbl_elf_risks.setRowCount(len(all_rows))
                for r_idx, sym in enumerate(all_rows):
                    it_lv = QTableWidgetItem(sym.risk_level)
                    _set_status_item(it_lv, sym.risk_level)
                    self.tbl_elf_risks.setItem(r_idx, 0, it_lv)
                    self.tbl_elf_risks.setItem(r_idx, 1, QTableWidgetItem(sym.name))
                    self.tbl_elf_risks.setItem(r_idx, 2, QTableWidgetItem(f"0x{sym.address:08X}"))
                    self.tbl_elf_risks.setItem(r_idx, 3, QTableWidgetItem(str(sym.size)))
                    self.tbl_elf_risks.setItem(r_idx, 4, QTableWidgetItem(f"[{sym.region}] {sym.reason}"))
            else:
                self.lbl_elf_summary.setText(f"{mem_rep.summary}\n（当前为 RISC-V ELF，H7 DTCMRAM 审计仅针对 STM32H7）")
                self.tbl_elf_risks.setRowCount(0)
            self.append_log(f"ELF 内存与符号审计完成：{mem_rep.summary}")

        self._start_worker("解析 ELF 内存占用与符号表", _task, _done)

    # ------------------------------------------------------------------
    # 子页 5.3：独立固件一键烧录与芯片急救（P0-4）
    # ------------------------------------------------------------------
    def _build_subtab_firmware_flash(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        intro = QLabel(
            "用途：无需打开 VS Code / CubeProgrammer，直接拖入或选择 .elf / .hex / .bin 烧录；"
            "芯片误配 SWD 引脚连不上时，可用「复位连接探测」或「全片擦除救砖」。"
        )
        intro.setStyleSheet("color: #57606A;")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form_box = QGroupBox("烧录目标与 OpenOCD 参数")
        grid = QGridLayout(form_box)

        self.cb_fw_platform = QComboBox()
        self.cb_fw_platform.addItems(["STM32 (ARM xPack OpenOCD)", "先楫 HPM (RISC-V OpenOCD)"])
        self.cb_fw_platform.currentIndexChanged.connect(self._sync_flash_panel_defaults)

        self.ed_fw_openocd = QLineEdit()
        self.cb_fw_iface = QComboBox()
        self.cb_fw_iface.setEditable(True)
        self.cb_fw_target = QComboBox()
        self.cb_fw_target.setEditable(True)

        self.ed_fw_file = DropLineEdit()
        self.ed_fw_file.setPlaceholderText("拖拽或选择待烧录固件：.elf / .hex / .bin")
        btn_pick_fw = QPushButton("选择固件...")
        btn_pick_fw.clicked.connect(self._browse_firmware_file)

        self.ed_fw_bin_addr = QLineEdit("0x08000000")
        self.ed_fw_bin_addr.setPlaceholderText("仅 .bin 固件生效，STM32 默认 0x08000000")

        grid.addWidget(QLabel("芯片平台："), 0, 0)
        grid.addWidget(self.cb_fw_platform, 0, 1, 1, 2)
        grid.addWidget(QLabel("OpenOCD："), 1, 0)
        grid.addWidget(self.ed_fw_openocd, 1, 1, 1, 2)
        grid.addWidget(QLabel("下载器脚本："), 2, 0)
        grid.addWidget(self.cb_fw_iface, 2, 1, 1, 2)
        grid.addWidget(QLabel("目标脚本："), 3, 0)
        grid.addWidget(self.cb_fw_target, 3, 1, 1, 2)
        grid.addWidget(QLabel("固件文件："), 4, 0)
        grid.addWidget(self.ed_fw_file, 4, 1)
        grid.addWidget(btn_pick_fw, 4, 2)
        grid.addWidget(QLabel(".bin 起始地址："), 5, 0)
        grid.addWidget(self.ed_fw_bin_addr, 5, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(form_box)

        btn_row = QHBoxLayout()
        self.btn_fw_flash = QPushButton("一键烧录并校验复位")
        self.btn_fw_flash.setObjectName("PrimaryBtn")
        self.btn_fw_flash.clicked.connect(lambda: self._run_firmware_op("flash"))

        self.btn_fw_under_reset = QPushButton("复位连接探测 (Connect Under Reset)")
        self.btn_fw_under_reset.clicked.connect(lambda: self._run_firmware_op("connect_under_reset"))

        self.btn_fw_chip_info = QPushButton("读取芯片 Flash / 内核信息")
        self.btn_fw_chip_info.clicked.connect(lambda: self._run_firmware_op("chip_info"))

        self.btn_fw_erase = QPushButton("全片擦除救砖 (Mass Erase)")
        self.btn_fw_erase.setObjectName("DangerBtn")
        self.btn_fw_erase.clicked.connect(lambda: self._run_firmware_op("mass_erase"))

        for b in (self.btn_fw_flash, self.btn_fw_under_reset, self.btn_fw_chip_info, self.btn_fw_erase):
            btn_row.addWidget(b)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self.txt_fw_output = QPlainTextEdit()
        self.txt_fw_output.setMinimumHeight(190)
        self.txt_fw_output.setReadOnly(True)
        self.txt_fw_output.setPlaceholderText("烧录与芯片急救输出日志将在此显示...")
        self.txt_fw_output.setStyleSheet(
            "font-family: 'Consolas', 'Cascadia Mono', monospace; font-size: 8.5pt; background-color: #FAFBFD;"
        )
        layout.addWidget(self.txt_fw_output, stretch=1)

        self._sync_flash_panel_defaults()
        return w

    def _sync_flash_panel_defaults(self) -> None:
        is_hpm = self.cb_fw_platform.currentIndex() == 1
        self.cb_fw_iface.clear()
        self.cb_fw_target.clear()
        if not is_hpm:
            ocd = self.ed_cfg_openocd.text().strip() or self.ed_handshake_ocd.text().strip()
            if ocd:
                self.ed_fw_openocd.setText(ocd)
            self.cb_fw_iface.addItems(["interface/cmsis-dap.cfg", "interface/stlink.cfg", "interface/jlink.cfg"])
            self.cb_fw_target.addItems([
                "target/stm32h7x.cfg",
                "target/stm32f4x.cfg",
                "target/stm32f1x.cfg",
                "target/stm32g4x.cfg",
                "target/stm32l4x.cfg",
            ])
            self.ed_fw_bin_addr.setText("0x08000000")
        else:
            sdk = self._selected_hpm_sdk() or (self.hpm_sdks[0] if self.hpm_sdks else None)
            if sdk and sdk.openocd_exe:
                self.ed_fw_openocd.setText(sdk.openocd_exe)
            self.cb_fw_iface.addItems(list(HPM_PROBES.values()))
            self.cb_fw_target.addItems([
                "soc/hpm6750-single-core.cfg",
                "soc/hpm6750-dual-core.cfg",
                "soc/hpm5300.cfg",
                "soc/hpm6280-single-core.cfg",
                "soc/hpm6300.cfg",
                "soc/hpm6800.cfg",
            ])
            self.ed_fw_bin_addr.setText("0x80000000")

    def _browse_firmware_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择固件文件",
            self._safe_dialog_dir(self.ed_fw_file.text().strip()),
            "Firmware (*.elf *.hex *.bin);;All (*.*)",
        )
        if chosen:
            self.ed_fw_file.setText(chosen)

    def _run_firmware_op(self, action: str) -> None:
        ocd = self.ed_fw_openocd.text().strip()
        iface = self.cb_fw_iface.currentText().strip()
        target = self.cb_fw_target.currentText().strip()
        fw = self.ed_fw_file.text().strip()
        bin_addr = self.ed_fw_bin_addr.text().strip()

        if action == "flash" and not fw:
            QMessageBox.information(self, "提示", "请先选择要烧录的 .elf / .hex / .bin 固件文件。")
            return
        if action == "mass_erase":
            reply = QMessageBox.warning(
                self,
                "确认全片擦除 (Mass Erase)",
                "全片擦除将清空目标芯片 Flash 中的全部程序与数据，确定继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        is_hpm = self.cb_fw_platform.currentIndex() == 1
        scripts_dir = ""
        if is_hpm:
            sdk = self._selected_hpm_sdk() or (self.hpm_sdks[0] if self.hpm_sdks else None)
            if sdk:
                scripts_dir = sdk.openocd_scripts_dir

        self.txt_fw_output.setPlainText("正在通过 OpenOCD 执行硬件操作，请稍候...")

        def _done(res: FirmwareOpResult) -> None:
            self.txt_fw_output.setPlainText(
                f"结果：{'[成功]' if res.ok else '[失败]'} {res.summary}\n"
                f"命令：{res.command}\n\n"
                f"{res.raw_output}"
            )
            self.append_log(f"硬件操作 [{action}]：{res.summary}")

        self._start_worker(
            f"OpenOCD {action}",
            lambda: run_openocd_firmware_op(
                openocd_path=ocd,
                action=action,
                interface_cfg=iface,
                target_cfg=target,
                firmware_path=fw,
                bin_addr=bin_addr,
                scripts_dir=scripts_dir,
            ),
            _done,
            disable_widgets=[self.btn_fw_flash, self.btn_fw_under_reset, self.btn_fw_chip_info, self.btn_fw_erase],
        )

    # ------------------------------------------------------------------
    # 子页 5.4：先楫 HPM6750 等 RISC-V 芯片 VS Code 配置（替代 SES）（P2）
    # ------------------------------------------------------------------
    def _build_subtab_hpm_vscode(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        desc = QLabel(
            "用途：用 VS Code + CMake + Ninja + RISC-V GCC + 先楫 OpenOCD + clangd 替代 SEGGER Embedded Studio (SES)。\n"
            "隔离机制：全部配置写入该 HPM 工程独立的 .vscode/ 与 .clangd，绝不污染 STM32 全局设置；支持多套 sdk_env 自由切换。"
        )
        desc.setStyleSheet("color: #0969DA;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        box = QGroupBox("先楫 sdk_env 与 HPM 工程配置")
        grid = QGridLayout(box)
        grid.setVerticalSpacing(8)

        sdk_row = QHBoxLayout()
        self.cb_hpm_sdk = QComboBox()
        self.cb_hpm_sdk.currentIndexChanged.connect(self._on_hpm_sdk_changed)
        btn_rescan_hpm = QPushButton("重新探测")
        btn_rescan_hpm.clicked.connect(self._rescan_hpm_sdks_action)
        btn_pick_hpm_sdk = QPushButton("选 sdk_env...")
        btn_pick_hpm_sdk.clicked.connect(self._browse_hpm_sdk_action)
        sdk_row.addWidget(self.cb_hpm_sdk, stretch=1)
        sdk_row.addWidget(btn_rescan_hpm)
        sdk_row.addWidget(btn_pick_hpm_sdk)

        self.lbl_hpm_sdk_detail = QLabel("待探测本机先楫 sdk_env...")
        self.lbl_hpm_sdk_detail.setStyleSheet("color: #57606A;")
        self.lbl_hpm_sdk_detail.setWordWrap(True)

        self.cb_hpm_chip = QComboBox()
        for k, meta in HPM_CHIP_CATALOG.items():
            self.cb_hpm_chip.addItem(f"{k} — {meta['desc']}", userData=k)

        self.cb_hpm_probe = QComboBox()
        self.cb_hpm_probe.addItems(list(HPM_PROBES.keys()))

        self.ed_hpm_proj_dir = QLineEdit()
        self.ed_hpm_proj_dir.setPlaceholderText("选择 HPM CMake 工程根目录（含 CMakeLists.txt）")
        btn_pick_hpm_proj = QPushButton("浏览工程...")
        btn_pick_hpm_proj.clicked.connect(self._browse_hpm_project_dir)

        self.ed_hpm_elf_rel = QLineEdit("build/output/demo.elf")

        grid.addWidget(QLabel("选择 sdk_env："), 0, 0)
        grid.addLayout(sdk_row, 0, 1, 1, 2)
        grid.addWidget(QLabel("SDK 详情："), 1, 0)
        grid.addWidget(self.lbl_hpm_sdk_detail, 1, 1, 1, 2)
        grid.addWidget(QLabel("目标芯片/板卡："), 2, 0)
        grid.addWidget(self.cb_hpm_chip, 2, 1, 1, 2)
        grid.addWidget(QLabel("调试下载器："), 3, 0)
        grid.addWidget(self.cb_hpm_probe, 3, 1, 1, 2)
        grid.addWidget(QLabel("HPM 工程目录："), 4, 0)
        grid.addWidget(self.ed_hpm_proj_dir, 4, 1)
        grid.addWidget(btn_pick_hpm_proj, 4, 2)
        grid.addWidget(QLabel("ELF 相对路径："), 5, 0)
        grid.addWidget(self.ed_hpm_elf_rel, 5, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(box)

        btn_gen_hpm = QPushButton("一键生成 HPM VS Code 替代 SES 配置（settings + .clangd + tasks + launch）")
        btn_gen_hpm.setObjectName("PrimaryBtn")
        btn_gen_hpm.clicked.connect(self._apply_hpm_vscode_config)
        layout.addWidget(btn_gen_hpm, alignment=Qt.AlignmentFlag.AlignLeft)

        hpm_tip = QLabel(
            "调试提示：RISC-V 芯片不使用 cortex-debug；推荐在 VS Code 安装插件 eclipse-cdt.cdt-gdb-vscode（CDT GDB Debug Adapter），"
            "安装后按 F5 即可通过生成的 launch.json 连上先楫 OpenOCD 单步断点调试。"
        )
        hpm_tip.setStyleSheet("color: #57606A;")
        hpm_tip.setWordWrap(True)
        layout.addWidget(hpm_tip)

        # 下半区：老 SES .emProject 方案 1（compile_commands.json + 极简 .clangd，彻底消除红波浪线）
        ses_box = QGroupBox("老 SES (.emProject) 零红线接管（方案 1：生成本机 compile_commands.json + 极简 .clangd）")
        sgrid = QGridLayout(ses_box)
        sgrid.setVerticalSpacing(8)
        ses_desc = QLabel(
            "适用场景：已有 SEGGER Embedded Studio 工程（如 rm2025_hpm/core0.emProject），自动提取全部源码/宏/头文件与本机 SES 标准库，"
            "生成 compile_commands.json（自动加入 .gitignore 不污染 Git）和 11 行通用 .clangd，消除编辑器假红线。"
        )
        ses_desc.setStyleSheet("color: #57606A;")
        ses_desc.setWordWrap(True)

        self.ed_ses_emproj = QLineEdit()
        self.ed_ses_emproj.setPlaceholderText("选择旧 SES 工程文件（如 core0.emProject）")
        btn_pick_emp = QPushButton("选择 .emProject...")
        btn_pick_emp.clicked.connect(self._browse_ses_emproject)

        self.cb_ses_inst = QComboBox()
        self.cb_ses_inst.setEditable(True)
        for inst in detect_ses_installations():
            self.cb_ses_inst.addItem(inst.display_label, userData=inst.root_dir)
        if self.cb_ses_inst.count() == 0:
            self.cb_ses_inst.addItem("自动探测 / 可手填 SES 安装根目录", userData="")

        self.cb_ses_cfg = QComboBox()
        self.cb_ses_cfg.addItems(["Debug", "Release"])

        self.ed_ses_monorepo = QLineEdit()
        self.ed_ses_monorepo.setPlaceholderText("可选：填上级多板总仓根目录则合并追加到总仓 .vscode/（留空=写到当前工程目录）")
        btn_pick_ses_mono = QPushButton("选总仓...")
        btn_pick_ses_mono.clicked.connect(self._browse_ses_monorepo)

        self.chk_ses_gen_tasks = QCheckBox(
            "同步生成/合并 .vscode/tasks.json（隐藏长命令回显 + 单行绿字成功摘要 + 烧录）与 launch.json（CDT GDB 调试）"
        )
        self.chk_ses_gen_tasks.setChecked(True)
        self.chk_ses_portable = QCheckBox(
            "团队可共享模式（零盘符硬编码：使用 ${config:embedded.seggerEmBuildPath} / ${config:embedded.riscvGdbPath}）"
        )
        self.chk_ses_portable.setChecked(True)

        ses_btn_row = QHBoxLayout()
        btn_gen_ses_cc = QPushButton("一键执行老 SES 方案 1（compile_commands + 极简 .clangd + 可选 tasks/launch）")
        btn_gen_ses_cc.setObjectName("PrimaryBtn")
        btn_gen_ses_cc.clicked.connect(self._apply_ses_plan1_action)
        btn_verify_ses = QPushButton("一键试编 + clangd 零红线验收")
        btn_verify_ses.clicked.connect(self._verify_ses_project_action)
        ses_btn_row.addWidget(btn_gen_ses_cc)
        ses_btn_row.addWidget(btn_verify_ses)
        ses_btn_row.addStretch()

        sgrid.addWidget(ses_desc, 0, 0, 1, 3)
        sgrid.addWidget(QLabel(".emProject 文件："), 1, 0)
        sgrid.addWidget(self.ed_ses_emproj, 1, 1)
        sgrid.addWidget(btn_pick_emp, 1, 2)
        sgrid.addWidget(QLabel("总仓根目录(可选)："), 2, 0)
        sgrid.addWidget(self.ed_ses_monorepo, 2, 1)
        sgrid.addWidget(btn_pick_ses_mono, 2, 2)
        sgrid.addWidget(QLabel("本机 SES 目录："), 3, 0)
        sgrid.addWidget(self.cb_ses_inst, 3, 1)
        sgrid.addWidget(self.cb_ses_cfg, 3, 2)
        sgrid.addWidget(self.chk_ses_gen_tasks, 4, 0, 1, 3)
        sgrid.addWidget(self.chk_ses_portable, 5, 0, 1, 3)
        sgrid.addLayout(ses_btn_row, 6, 0, 1, 3)
        sgrid.setColumnStretch(1, 1)
        layout.addWidget(ses_box)

        layout.addStretch()
        return w

    def _populate_hpm_sdks(self, sdks: list[HpmSdkInstallation]) -> None:
        self.hpm_sdks = list(sdks)
        self.cb_hpm_sdk.blockSignals(True)
        self.cb_hpm_sdk.clear()
        if not self.hpm_sdks:
            self.cb_hpm_sdk.addItem("未探测到先楫 sdk_env（可在第 3 页一键下载或手动选目录）", userData=None)
        else:
            for sdk in self.hpm_sdks:
                self.cb_hpm_sdk.addItem(sdk.display_label, userData=sdk)
        self.cb_hpm_sdk.blockSignals(False)
        self._on_hpm_sdk_changed(self.cb_hpm_sdk.currentIndex())

    def _selected_hpm_sdk(self) -> Optional[HpmSdkInstallation]:
        data = self.cb_hpm_sdk.currentData()
        return data if isinstance(data, HpmSdkInstallation) else None

    def _on_hpm_sdk_changed(self, _index: int) -> None:
        sdk = self._selected_hpm_sdk()
        if sdk is None:
            self.lbl_hpm_sdk_detail.setText("未选中 sdk_env：可在「工具链与离线包」页下载官方最新版到 E:\\Tools\\hpm_sdk_env。")
            return
        self.lbl_hpm_sdk_detail.setText(
            f"版本：v{sdk.version or '未知'} | RISC-V GCC：{sdk.gcc_exe or '未找到'}\n"
            f"HPM OpenOCD：{sdk.openocd_exe or '未找到'} | 脚本：{sdk.openocd_scripts_dir or '未找到'}"
        )

    def _rescan_hpm_sdks_action(self) -> None:
        root = Path(self.ed_install_root.text().strip() or self._default_tools_root)
        sdks = detect_hpm_sdks(extra_roots=[root / "hpm_sdk_env"])
        self._populate_hpm_sdks(sdks)
        self.append_log(f"先楫 sdk_env 探测完成：共发现 {len(sdks)} 套。")

    def _browse_hpm_sdk_action(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择先楫 sdk_env 根目录（含 hpm_sdk）", self._safe_dialog_dir())
        if not chosen:
            return
        inst = inspect_hpm_sdk_dir(chosen, source="Manual")
        if inst is None:
            QMessageBox.warning(self, "无效目录", f"在 {chosen} 下未找到 hpm_sdk 子目录。")
            return
        merged = [inst] + [s for s in self.hpm_sdks if os.path.normcase(s.root_dir) != os.path.normcase(inst.root_dir)]
        self._populate_hpm_sdks(merged)

    def _browse_hpm_project_dir(self) -> None:
        sdk = self._selected_hpm_sdk()
        hint = str(Path(sdk.hpm_sdk_base) / "samples") if sdk else ""
        chosen = QFileDialog.getExistingDirectory(self, "选择 HPM 工程目录", self._safe_dialog_dir(hint))
        if chosen:
            self.ed_hpm_proj_dir.setText(chosen)

    def _browse_ses_emproject(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择 SEGGER Embedded Studio 工程文件",
            self._safe_dialog_dir(self.ed_ses_emproj.text().strip()),
            "SES Project (*.emProject)",
        )
        if chosen:
            self.ed_ses_emproj.setText(chosen)

    def _browse_ses_monorepo(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择多板 Monorepo 总仓根目录", self._safe_dialog_dir(self.ed_ses_emproj.text().strip()))
        if chosen:
            self.ed_ses_monorepo.setText(chosen)

    def _resolve_ses_root_input(self) -> str:
        """正确解析可编辑 cb_ses_inst：手填文本优先，不让旧 item 的 userData 覆盖用户输入。"""
        txt = self.cb_ses_inst.currentText().strip()
        idx = self.cb_ses_inst.currentIndex()
        if idx >= 0 and txt == self.cb_ses_inst.itemText(idx):
            data = self.cb_ses_inst.itemData(idx)
            if data and Path(str(data)).is_dir():
                return str(data)
        return txt if Path(txt).is_dir() else ""

    def _verify_ses_project_action(self) -> None:
        emp = self.ed_ses_emproj.text().strip()
        if not emp or not Path(emp).is_file():
            QMessageBox.warning(self, "提示", "请先选择有效的 .emProject 文件。")
            return
        ses_root = self._resolve_ses_root_input()
        embuild = str(Path(ses_root) / "bin" / "emBuild.exe") if ses_root and (Path(ses_root) / "bin" / "emBuild.exe").is_file() else self.ed_cfg_segger_embuild.text().strip()
        clangd_exe = self.ed_cfg_clangd.text().strip()
        cfg_name = self.cb_ses_cfg.currentText().strip() or "Debug"

        def _done(res: ProjectVerifyResult) -> None:
            status_tag = "全部通过" if res.ok else "存在未通过项"
            files_txt = ", ".join(res.clangd_checked_files) or "无"
            msg = (
                f"验收结果：{status_tag}\n\n"
                f"1. SES 编译：{res.build_summary}\n"
                f"2. clangd 抽检（{files_txt}）："
                f"{'0 errors（零红线）' if res.clangd_ok else f'{res.clangd_error_count} 个错误'}\n\n"
                f"clangd 详情：\n{res.clangd_output}"
            )
            self.append_log(f"HPM SES 验收 [{status_tag}]：{res.build_summary} | clangd={res.clangd_error_count} errors")
            QMessageBox.information(self, "SES 试编与 clangd 验收结果", msg)

        self._start_worker(
            "SES 试编 + clangd 零红线验收",
            lambda: verify_project_build_and_clangd(
                project_dir=Path(emp).parent,
                clangd_path=clangd_exe,
                emproject_path=emp,
                ses_embuild_path=embuild,
                cmake_preset=cfg_name,
            ),
            _done,
        )

    def _apply_ses_plan1_action(self) -> None:
        emp = self.ed_ses_emproj.text().strip()
        if not emp or not Path(emp).is_file():
            QMessageBox.warning(self, "提示", "请先选择有效的 .emProject 文件。")
            return
        ses_root = self._resolve_ses_root_input()
        cfg_name = self.cb_ses_cfg.currentText().strip() or "Debug"
        mono_root = self.ed_ses_monorepo.text().strip() or None
        portable = self.chk_ses_portable.isChecked()
        try:
            res = generate_ses_clangd_and_compile_commands(
                emproject_path=emp,
                ses_root_dir=ses_root,
                config_name=cfg_name,
                ensure_gitignore=True,
                backup_mgr=self.backup_mgr,
            )
            extra_msg = ""
            if self.chk_ses_gen_tasks.isChecked():
                chip_key = self.cb_hpm_chip.currentData() or "HPM6750 (双核 / EVK2)"
                probe_label = self.cb_hpm_probe.currentText()
                tl = generate_ses_vscode_tasks_and_launch(
                    emproject_path=emp,
                    ses_root_dir=ses_root,
                    sdk=self._selected_hpm_sdk(),
                    chip_key=chip_key,
                    probe_label=probe_label,
                    config_name=cfg_name,
                    workspace_dir=mono_root,
                    portable_mode=portable,
                    backup_mgr=self.backup_mgr,
                )
                extra_msg = f"\n- tasks.json（清爽无回显）：{tl['tasks']}\n- launch.json：{tl['launch']}"
            self._refresh_snapshots_table()
            msg = (
                f"方案 1 生成完成：\n"
                f"- compile_commands.json：{res['compile_commands']}（{res['source_count']} 个源文件 / {res['include_count']} 个头目录 / {res['define_count']} 个宏）\n"
                f"- 极简 .clangd：{res['clangd']}\n"
                f"- SES 标准库头文件：{res['ses_include'] or '未检测到'}\n"
                f"- .gitignore：{'已自动追加 compile_commands.json' if res['gitignore_updated'] else '已包含 ignore 规则'}"
                f"{extra_msg}\n\n"
                "提示：回到 VS Code 按 Ctrl+Shift+P 运行「clangd: Restart language server」即可消除假红线。"
            )
            self.append_log(f"SES 方案 1 完成：{res['compile_commands']} ({res['source_count']} 源码)")
            QMessageBox.information(self, "生成完成", msg)
        except Exception as exc:
            QMessageBox.warning(self, "生成失败", str(exc))

    def _apply_hpm_vscode_config(self) -> None:
        sdk = self._selected_hpm_sdk()
        if sdk is None:
            QMessageBox.warning(self, "提示", "请先探测或选择有效的先楫 sdk_env 目录。")
            return
        proj_dir = self.ed_hpm_proj_dir.text().strip()
        if not proj_dir or not Path(proj_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的 HPM 工程目录。")
            return
        chip_key = self.cb_hpm_chip.currentData() or "HPM6750 (单核 / EVK2)"
        probe_label = self.cb_hpm_probe.currentText()
        elf_rel = self.ed_hpm_elf_rel.text().strip() or "build/output/demo.elf"
        try:
            files = generate_hpm_vscode_project_config(
                project_dir=proj_dir,
                sdk=sdk,
                chip_key=chip_key,
                probe_label=probe_label,
                elf_rel_path=elf_rel,
                backup_mgr=self.backup_mgr,
            )
            self._refresh_snapshots_table()
            msg = (
                f"已为 HPM 工程生成 VS Code 替代 SES 独立配置（使用 {sdk.display_label}）：\n"
                + "\n".join(f"- {k}: {v}" for k, v in files.items())
            )
            self.append_log(msg.replace("\n", " | "))
            QMessageBox.information(self, "HPM 配置完成", msg)
        except Exception as exc:
            QMessageBox.warning(self, "配置失败", str(exc))

    def _build_subtab_keil_migrate(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        self.ed_uvprojx = QLineEdit()
        self.ed_uvprojx.setPlaceholderText("选择旧 Keil 工程的 .uvprojx 文件")
        btn_pick_uv = QPushButton("选择 .uvprojx...")
        btn_pick_uv.clicked.connect(self._browse_uvprojx)
        btn_parse_uv = QPushButton("解析 Keil 工程")
        btn_parse_uv.setObjectName("PrimaryBtn")
        btn_parse_uv.clicked.connect(self._parse_uvprojx_action)
        top_row.addWidget(QLabel("Keil 工程："))
        top_row.addWidget(self.ed_uvprojx, stretch=1)
        top_row.addWidget(btn_pick_uv)
        top_row.addWidget(btn_parse_uv)
        layout.addLayout(top_row)

        self.txt_uv_summary = QPlainTextEdit()
        self.txt_uv_summary.setMinimumHeight(200)
        self.txt_uv_summary.setReadOnly(True)
        self.txt_uv_summary.setPlaceholderText("点击“解析 Keil 工程”查看芯片型号、宏定义、业务源码清单及跳过提示...")
        layout.addWidget(self.txt_uv_summary, stretch=1)

        mode_row = QHBoxLayout()

        mode_a = QGroupBox("模式 A（零侵入）：仅在旧 Keil 工程根目录生成 .clangd")
        ma_layout = QVBoxLayout(mode_a)
        ma_desc = QLabel(
            "带来效果：零风险不改旧工程任何代码与编译方式——继续用 Keil 编译烧录，同时在 VS Code 里享受 0 红线毫秒跳转与补全。"
        )
        ma_desc.setWordWrap(True)
        ma_desc.setStyleSheet("color: #57606A;")
        ma_layout.addWidget(ma_desc)
        btn_mode_a = QPushButton("执行模式 A：生成旧工程 .clangd")
        btn_mode_a.setObjectName("PrimaryBtn")
        btn_mode_a.clicked.connect(self._run_keil_mode_a)
        ma_layout.addWidget(btn_mode_a, alignment=Qt.AlignmentFlag.AlignLeft)
        mode_row.addWidget(mode_a, stretch=1)

        mode_b = QGroupBox("模式 B（迁入 CMake）：将业务 .c / 头文件 / 宏合并入新 CMakeLists.txt")
        mb_layout = QVBoxLayout(mode_b)
        mb_notice = QLabel(
            "带来效果：把老工程业务代码自动接进 CubeMX 新建的 CMake+GCC+Ninja 骨架，彻底摆脱 Keil；"
            "自动跳过 Keil 专属 .sct / ARMCC 启动汇编避免编译报错。"
        )
        mb_notice.setWordWrap(True)
        mb_notice.setStyleSheet("color: #9A6700;")
        mb_pick_row = QHBoxLayout()
        self.ed_target_cmake = QLineEdit()
        self.ed_target_cmake.setPlaceholderText("选择目标 CubeMX CMakeLists.txt")
        btn_pick_cmake = QPushButton("浏览...")
        btn_pick_cmake.clicked.connect(self._browse_target_cmake)
        mb_pick_row.addWidget(self.ed_target_cmake, stretch=1)
        mb_pick_row.addWidget(btn_pick_cmake)
        mb_btn_row = QHBoxLayout()
        btn_mode_b = QPushButton("执行模式 B：合并写入目标 CMakeLists.txt")
        btn_mode_b.setObjectName("PrimaryBtn")
        btn_mode_b.clicked.connect(self._run_keil_mode_b)
        btn_compat_scan = QPushButton("Keil → GCC 兼容体检")
        btn_compat_scan.clicked.connect(self._scan_keil_gcc_compat_action)
        btn_build_dsp = QPushButton("一键编库并链接 CMSIS-DSP (.a)")
        btn_build_dsp.clicked.connect(self._build_cmsis_dsp_lib_action)
        mb_btn_row.addWidget(btn_mode_b)
        mb_btn_row.addWidget(btn_compat_scan)
        mb_btn_row.addWidget(btn_build_dsp)
        mb_btn_row.addStretch()

        mb_layout.addWidget(mb_notice)
        mb_layout.addLayout(mb_pick_row)
        mb_layout.addLayout(mb_btn_row)
        mode_row.addWidget(mode_b, stretch=1)

        layout.addLayout(mode_row)
        return w

    def _browse_uvprojx(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 Keil .uvprojx", self._safe_dialog_dir(self.ed_uvprojx.text().strip()), "Keil Project (*.uvprojx)")
        if chosen:
            self.ed_uvprojx.setText(chosen)
            self._parse_uvprojx_action()

    def _browse_target_cmake(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择目标 CMakeLists.txt", self._safe_dialog_dir(self.ed_target_cmake.text().strip()), "CMakeLists.txt (CMakeLists.txt)")
        if chosen:
            self.ed_target_cmake.setText(chosen)

    def _parse_uvprojx_action(self) -> None:
        uv = self.ed_uvprojx.text().strip()
        if not uv:
            return
        try:
            info = parse_uvprojx(uv)
            self.parsed_uvprojx = info
            lines = [
                f"工程根目录：{info.project_root}",
                f"Target：{info.target_name} | 芯片：{info.device} | mcpu：{info.mcpu} | OpenOCD：{info.openocd_target}",
                f"宏定义 ({len(info.defines)})：{', '.join(info.defines)}",
                f"Include 目录 ({len(info.include_paths)})：",
                *[f"  - {p}" for p in info.include_paths],
                f"识别到业务源码 ({len(info.user_sources)} / 全部 {len(info.all_sources)})：",
                *[f"  - {s}" for s in info.user_sources],
            ]
            if info.warnings:
                lines.append("\n迁移提示与跳过警告：")
                lines.extend(f"  [!] {w}" for w in info.warnings)
            if info.skipped_files:
                lines.append("已跳过的 Keil 专属文件：")
                lines.extend(f"  - {sf}" for sf in info.skipped_files)
            self.txt_uv_summary.setPlainText("\n".join(lines))
            self.append_log(f"Keil 工程解析成功：{info.device}（业务源码 {len(info.user_sources)} 个）")
        except Exception as exc:
            QMessageBox.warning(self, "解析失败", str(exc))

    def _run_keil_mode_a(self) -> None:
        if self.parsed_uvprojx is None:
            self._parse_uvprojx_action()
        if self.parsed_uvprojx is None:
            return
        gcc_bin = self.ed_cfg_arm_bin.text().strip()
        gcc_exe = str(Path(gcc_bin) / "arm-none-eabi-gcc.exe") if gcc_bin else ""
        try:
            out_path = generate_clangd_for_keil_mode_a(
                self.parsed_uvprojx,
                arm_gcc_exe=gcc_exe,
                backup_mgr=self.backup_mgr,
            )
            self.append_log(f"模式 A 完成：已生成 {out_path}")
            self._refresh_snapshots_table()
            QMessageBox.information(self, "模式 A 完成", f"已在旧工程根目录生成 .clangd：\n{out_path}")
        except Exception as exc:
            QMessageBox.warning(self, "生成失败", str(exc))

    def _run_keil_mode_b(self) -> None:
        if self.parsed_uvprojx is None:
            self._parse_uvprojx_action()
        if self.parsed_uvprojx is None:
            return
        cmake_path = self.ed_target_cmake.text().strip()
        if not cmake_path or not Path(cmake_path).is_file():
            QMessageBox.warning(self, "提示", "请先选择目标 CubeMX 生成的新 CMakeLists.txt。")
            return
        try:
            res = migrate_keil_to_cmake_mode_b(self.parsed_uvprojx, cmake_path, backup_mgr=self.backup_mgr)
            msg = (
                f"已合并写入：{cmake_path}\n"
                f"新增业务源码：{len(res['added_sources'])} 个\n"
                f"新增头文件目录：{len(res['added_includes'])} 个\n"
                f"新增宏定义：{len(res['added_defines'])} 个\n"
                f"已跳过 Keil 专属文件：{len(res['skipped_files'])} 个（不硬转 .sct / 启动汇编）"
            )
            self.append_log(msg.replace("\n", " | "))
            self._refresh_snapshots_table()
            QMessageBox.information(self, "模式 B 完成", msg)
        except Exception as exc:
            QMessageBox.warning(self, "迁移失败", str(exc))

    def _scan_keil_gcc_compat_action(self) -> None:
        cmake_path = self.ed_target_cmake.text().strip()
        proj_dir = str(Path(cmake_path).parent) if cmake_path and Path(cmake_path).is_file() else (
            self.parsed_uvprojx.project_root if self.parsed_uvprojx else ""
        )
        if not proj_dir or not Path(proj_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先解析 .uvprojx 或选择目标 CMakeLists.txt。")
            return
        try:
            rep: KeilGccCompatReport = scan_keil_gcc_compatibility(proj_dir, uvprojx_info=self.parsed_uvprojx)
            lines = [
                f"=== Keil → GCC 14 兼容性体检 ({proj_dir}) ===",
                rep.summary,
                f"状态：手写 stdint={'是' if rep.has_manual_stdint else '否'} | "
                f"Keil __packed={'是' if rep.has_packed_usage else '否'} | "
                f"需要 CMSIS-DSP={'是' if rep.needs_cmsis_dsp else '否'} | "
                f"已链接 GCC DSP库={'是' if rep.has_gcc_dsp_lib else '否'}",
                "",
            ]
            for it in rep.issues:
                loc = f"{it.file_rel}:{it.line_no}" if it.line_no else it.file_rel
                lines.append(f"[{it.severity.upper()}] {loc} — {it.detail}")
                lines.append(f"    建议：{it.suggestion}")
            self.txt_uv_summary.setPlainText("\n".join(lines))
            self.append_log(f"Keil→GCC 兼容体检完成：{rep.summary}")
        except Exception as exc:
            QMessageBox.warning(self, "体检失败", str(exc))

    def _build_cmsis_dsp_lib_action(self) -> None:
        cmake_path = self.ed_target_cmake.text().strip()
        if not cmake_path or not Path(cmake_path).is_file():
            QMessageBox.warning(self, "提示", "请先选择目标 CubeMX 的 CMakeLists.txt。")
            return
        gcc_bin = self.ed_cfg_arm_bin.text().strip()
        if not gcc_bin or not (Path(gcc_bin) / "arm-none-eabi-gcc.exe").is_file():
            QMessageBox.warning(self, "提示", "未定位到 arm-none-eabi-gcc bin 目录，请先完成第 1 页体检。")
            return
        proj_dir = str(Path(cmake_path).parent)
        if self.parsed_uvprojx:
            mcpu = self.parsed_uvprojx.mcpu
        else:
            _, chip_hint = detect_project_name_and_chip(proj_dir)
            mcpu = guess_mcpu(chip_hint)
        packs_dir = self.env_report.keil.packs_dir if self.env_report else ""

        def _done(res: dict) -> None:
            self._refresh_snapshots_table()
            msg = (
                f"已基于本机 CMSIS-DSP {res['dsp_version']} 编译静态库：\n"
                f"- 输出：{res['lib_path']}（{res['size_bytes'] / 1024.0:.1f} KB）\n"
                f"- 已编译源码：{len(res['compiled_sources'])} 个\n"
                f"- CMakeLists.txt 链接：{'已自动追加 target_link_libraries' if res['cmake_linked'] else '已存在，跳过重复添加'}"
            )
            self.append_log(f"CMSIS-DSP GCC 静态库生成完成：{res['lib_rel']} ({len(res['compiled_sources'])} 个源文件)")
            QMessageBox.information(self, "CMSIS-DSP 编译完成", msg)

        self._start_worker(
            f"编译本地 CMSIS-DSP 静态库 ({mcpu})",
            lambda: build_cmsis_dsp_gcc_static_lib(
                project_dir=proj_dir,
                arm_gcc_bin_dir=gcc_bin,
                mcpu=mcpu,
                packs_dir=packs_dir,
                link_to_cmake=True,
                backup_mgr=self.backup_mgr,
            ),
            _done,
        )

    # ------------------------------------------------------------------
    # 页 6：备份回滚与快照管理
    # ------------------------------------------------------------------
    def _build_page_backup(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("配置快照备份与一键回滚")
        title.setStyleSheet("font-size: 13pt; font-weight: 600;")
        btn_refresh = QPushButton("刷新快照")
        btn_refresh.clicked.connect(self._refresh_snapshots_table)
        btn_restore = QPushButton("一键还原选中快照")
        btn_restore.setObjectName("PrimaryBtn")
        btn_restore.clicked.connect(self._restore_selected_snapshot)
        btn_open_dir = QPushButton("打开备份目录")
        btn_open_dir.clicked.connect(self._open_backup_dir)

        header.addWidget(title)
        header.addStretch()
        header.addWidget(btn_refresh)
        header.addWidget(btn_restore)
        header.addWidget(btn_open_dir)
        layout.addLayout(header)

        self.tbl_snaps = QTableWidget(0, 5)
        self.tbl_snaps.setHorizontalHeaderLabels(["快照时间", "类型", "标签", "目标路径", "说明"])
        self.tbl_snaps.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_snaps.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_snaps.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_snaps.verticalHeader().setVisible(False)
        hdr = self.tbl_snaps.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tbl_snaps)

        self._snapshots_cache = []
        return page

    def _refresh_snapshots_table(self) -> None:
        snaps = self.backup_mgr.list_snapshots()
        self._snapshots_cache = snaps
        self.tbl_snaps.setRowCount(len(snaps))
        for row, snap in enumerate(snaps):
            self.tbl_snaps.setItem(row, 0, QTableWidgetItem(snap.timestamp))
            self.tbl_snaps.setItem(row, 1, QTableWidgetItem("User PATH" if snap.kind == "user_path" else "文件"))
            self.tbl_snaps.setItem(row, 2, QTableWidgetItem(snap.tag))
            self.tbl_snaps.setItem(row, 3, QTableWidgetItem(snap.target))
            self.tbl_snaps.setItem(row, 4, QTableWidgetItem(snap.description))

    def _restore_selected_snapshot(self) -> None:
        row = self.tbl_snaps.currentRow()
        if row < 0 or row >= len(self._snapshots_cache):
            QMessageBox.information(self, "提示", "请先在列表中选择一条要还原的快照。")
            return
        snap = self._snapshots_cache[row]
        reply = QMessageBox.question(
            self,
            "确认一键还原",
            f"确定将目标还原至该快照状态？\n\n时间：{snap.timestamp}\n目标：{snap.target}\n说明：{snap.description}",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            msg = self.backup_mgr.restore_snapshot(
                snap.snapshot_id,
                user_path_writer=set_user_path_via_dotnet,
            )
            self.append_log(f"还原成功：{msg}")
            QMessageBox.information(self, "还原成功", msg)
        except Exception as exc:
            self.append_log(f"[ERROR] 快照还原失败：{exc}")
            QMessageBox.warning(self, "还原失败", str(exc))

    def _open_backup_dir(self) -> None:
        self.backup_mgr.backup_root.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.backup_mgr.backup_root))
