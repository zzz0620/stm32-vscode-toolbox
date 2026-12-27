"""界面共享状态：各页面通过 AppState 读写工具路径、体检结果与选中的 SDK，不再跨页读取别人的控件文本。"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Signal

from core.env_scanner import EnvironmentReport, HandshakeResult, KeilInstallation, VSCodePaths, detect_vscode
from core.extensions import ExtensionItem
from core.hpm.sdk import HpmSdkInstallation
from core.paths import default_tools_root


@dataclass
class ToolPaths:
    clangd: str = ""
    ninja: str = ""
    openocd: str = ""
    arm_bin: str = ""
    segger_embuild: str = ""
    riscv_gdb: str = ""
    default_svd: str = ""


@dataclass
class DownloadSettings:
    install_root: str = field(default_factory=default_tools_root)
    proxy_enabled: bool = False
    proxy_url: str = ""

    @property
    def effective_proxy(self) -> str:
        return self.proxy_url.strip() if self.proxy_enabled else ""


class AppState(QObject):
    env_report_changed = Signal(object)
    paths_changed = Signal()
    download_settings_changed = Signal()
    hpm_sdks_changed = Signal()
    hpm_sdk_selected = Signal()  # 先楫页面顶部的 sdk_env 选择变了（所有 HPM 子页跟着刷新板卡等）
    keil_changed = Signal()
    probe_detected = Signal(str)  # "cmsis-dap" | "stlink"
    svd_downloaded = Signal(str)
    snapshots_changed = Signal()
    ext_items_changed = Signal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.env_report: Optional[EnvironmentReport] = None
        self.paths = ToolPaths()
        self.download = DownloadSettings()
        self.hpm_sdks: list[HpmSdkInstallation] = []
        self.selected_hpm_sdk: Optional[HpmSdkInstallation] = None
        self.keil_installations: list[KeilInstallation] = []
        self.ext_items: list[ExtensionItem] = []
        self.ext_summary: Optional[dict] = None  # 后台算好的插件统计（含孤儿目录体积）
        self.last_handshake: Optional[HandshakeResult] = None
        self.installed_tool_bins: dict[str, str] = {}
        self._vscode_cache: Optional[VSCodePaths] = None

    # ------------------------------------------------------------------
    def vscode(self) -> VSCodePaths:
        if self.env_report is not None:
            return self.env_report.vscode
        if self._vscode_cache is None:
            self._vscode_cache = detect_vscode()
        return self._vscode_cache

    def current_hpm_sdk(self) -> Optional[HpmSdkInstallation]:
        return self.selected_hpm_sdk or (self.hpm_sdks[0] if self.hpm_sdks else None)

    def install_root(self) -> Path:
        return Path(self.download.install_root.strip() or default_tools_root())

    def arm_bin_dirs(self) -> list[str]:
        dirs = [self.paths.arm_bin]
        if self.env_report:
            for t in self.env_report.tools:
                if t.name == "arm-none-eabi-gcc" and t.active_path:
                    dirs.append(str(Path(t.active_path).parent))
        return [d for d in dict.fromkeys(dirs) if d]

    # ------------------------------------------------------------------
    def update_paths(self, **changes: str) -> None:
        new = replace(self.paths, **changes)
        if new != self.paths:
            self.paths = new
            self.paths_changed.emit()

    def fill_paths_if_empty(self, **values: str) -> None:
        changes = {k: v for k, v in values.items() if v and not getattr(self.paths, k)}
        if changes:
            self.update_paths(**changes)

    def update_download(self, **changes) -> None:
        new = replace(self.download, **changes)
        if new != self.download:
            self.download = new
            self.download_settings_changed.emit()

    def set_hpm_sdks(self, sdks: list[HpmSdkInstallation], keep_manual: bool = True) -> None:
        if keep_manual:
            manual = [s for s in self.hpm_sdks if s.source == "Manual"]
            keys = {s.root_dir.lower() for s in sdks}
            sdks = [m for m in manual if m.root_dir.lower() not in keys] + list(sdks)
        self.hpm_sdks = list(sdks)
        if self.selected_hpm_sdk and all(s.root_dir != self.selected_hpm_sdk.root_dir for s in self.hpm_sdks):
            self.selected_hpm_sdk = None
        self.hpm_sdks_changed.emit()
        sdk = self.current_hpm_sdk()
        if sdk:
            self.fill_paths_if_empty(riscv_gdb=sdk.gdb_exe)

    def select_hpm_sdk(self, sdk: Optional[HpmSdkInstallation]) -> None:
        self.selected_hpm_sdk = sdk
        self.hpm_sdk_selected.emit()

    def set_keil_installations(self, items: list[KeilInstallation]) -> None:
        self.keil_installations = list(items)
        self.keil_changed.emit()

    def set_env_report(self, report: EnvironmentReport) -> None:
        """体检完成：只填充用户尚未填写的路径，绝不覆盖手动修改。"""
        self.env_report = report
        tool_map = {t.name: t for t in report.tools}
        best_ocd = ""
        ocd = tool_map.get("openocd")
        if ocd:
            good = [c for c in ocd.candidates if c.status == "ok"]
            best_ocd = good[0].path if good else ocd.active_path
        gcc = tool_map.get("arm-none-eabi-gcc")
        self.fill_paths_if_empty(
            openocd=best_ocd,
            clangd=tool_map["clangd"].active_path if "clangd" in tool_map else "",
            ninja=tool_map["ninja"].active_path if "ninja" in tool_map else "",
            arm_bin=str(Path(gcc.active_path).parent) if gcc and gcc.active_path else "",
        )
        if report.proxy.enabled and report.proxy.url and not self.download.proxy_url:
            self.update_download(proxy_enabled=True, proxy_url=report.proxy.url)
        self.set_keil_installations(report.keil.installations)
        self.set_hpm_sdks(report.hpm_sdks)
        if not self.paths.default_svd:
            svd_dir = self.install_root() / "svd"
            if svd_dir.is_dir():
                hits = sorted(svd_dir.glob("*.svd"))
                if len(hits) == 1:
                    self.update_paths(default_svd=str(hits[0]))
        self.env_report_changed.emit(report)
        if report.probes:
            iface = report.probes[0].recommended_interface
            self.probe_detected.emit("stlink" if "stlink" in iface else "cmsis-dap")


TOOL_PATH_FIELDS = [f.name for f in fields(ToolPaths)]
