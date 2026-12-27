"""先楫 HPM 子页共用：顶部 sdk_env 选择条、子页基类（取当前 SDK、选目录、用 VS Code 打开、文本弹窗）。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QGroupBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from core.hpm.board import HpmBoard, board_in_dir, list_hpm_boards
from core.hpm.board_lib import list_library_boards, looks_like_eval_copy
from core.hpm.sdk import HPM_PROBES, HpmSdkInstallation, detect_hpm_sdks, inspect_hpm_sdk_dir
from core.proc import CREATE_NO_WINDOW
from ui.common import MONO_STYLE, AppContext, BasePage, button_row, hint_label

PROBE_FROM_BOARD = "按板卡默认（board yaml 的 openocd-probe）"


def probe_combo() -> QComboBox:
    cb = QComboBox()
    cb.addItems([PROBE_FROM_BOARD, *HPM_PROBES.keys()])
    return cb


def probe_label(cb: QComboBox) -> str:
    t = cb.currentText()
    return "" if t == PROBE_FROM_BOARD else t


def board_choices(sdk: Optional[HpmSdkInstallation], project_dir: str = "") -> list[tuple[str, HpmBoard]]:
    """板卡下拉框内容：工程自带板卡 → 本机板卡方案 → SDK 评估板。"""
    out: list[tuple[str, HpmBoard]] = []
    seen: set[str] = set()
    if project_dir and (Path(project_dir) / "boards").is_dir():
        for d in sorted((Path(project_dir) / "boards").iterdir()):
            b = board_in_dir(d, custom=True) if d.is_dir() else None
            if b is not None:
                out.append((f"[工程自带] {b.name} — {b.soc}", b))
                seen.add(b.name)
    for b in list_library_boards():
        if b.name in seen:
            continue
        tag = "[方案·评估板副本]" if looks_like_eval_copy(b.board_dir) else "[方案]"
        out.append((f"{tag} {b.name} — {b.soc}" + (f" + {b.on_board_ram.upper()}" if b.on_board_ram else ""), b))
        seen.add(b.name)
    for b in list_hpm_boards(sdk.hpm_sdk_base) if sdk else []:
        if b.name not in seen:
            out.append((f"[SDK 评估板] {b.display_label}", b))
    return out


class HpmSdkBar(QGroupBox):
    """HPM 页面顶部的 sdk_env 选择（三个子页共用，选择结果写入 AppState）。"""

    def __init__(self, page: BasePage) -> None:
        super().__init__("先楫 sdk_env")
        self.page = page
        self.state = page.state
        g = QGridLayout(self)
        self.cb_sdk = QComboBox()
        self.cb_sdk.currentIndexChanged.connect(self._on_changed)
        btn_rescan = QPushButton("重新探测")
        btn_rescan.clicked.connect(self._rescan)
        btn_pick = QPushButton("选 sdk_env...")
        btn_pick.clicked.connect(self._browse)
        self.lbl = hint_label("待探测本机先楫 sdk_env...")
        g.addWidget(QLabel("sdk_env："), 0, 0)
        g.addWidget(self.cb_sdk, 0, 1)
        g.addWidget(button_row(btn_rescan, btn_pick), 0, 2)
        g.addWidget(self.lbl, 1, 1, 1, 2)
        g.setColumnStretch(1, 1)
        self.state.hpm_sdks_changed.connect(self.populate)
        self.populate()

    def populate(self) -> None:
        self.cb_sdk.blockSignals(True)
        self.cb_sdk.clear()
        if not self.state.hpm_sdks:
            self.cb_sdk.addItem("未探测到先楫 sdk_env（可在「工具链与离线包」页下载或手动选目录）", userData=None)
        for sdk in self.state.hpm_sdks:
            self.cb_sdk.addItem(sdk.display_label, userData=sdk)
        sel = self.state.selected_hpm_sdk
        if sel is not None:
            for i in range(self.cb_sdk.count()):
                d = self.cb_sdk.itemData(i)
                if isinstance(d, HpmSdkInstallation) and d.root_dir == sel.root_dir:
                    self.cb_sdk.setCurrentIndex(i)
        self.cb_sdk.blockSignals(False)
        self._on_changed(self.cb_sdk.currentIndex())

    def _on_changed(self, _idx: int) -> None:
        d = self.cb_sdk.currentData()
        sdk = d if isinstance(d, HpmSdkInstallation) else None
        if sdk is None:
            self.lbl.setText(f"未选中 sdk_env：可在「工具链与离线包」页下载官方版到 {self.state.install_root() / 'hpm_sdk_env'}。")
        else:
            self.lbl.setText(
                f"版本：v{sdk.version or '未知'} | RISC-V GCC：{sdk.gcc_exe or '未找到'}\n"
                f"HPM OpenOCD：{sdk.openocd_exe or '未找到'} | 脚本：{sdk.openocd_scripts_dir or '未找到'}"
            )
        self.state.select_hpm_sdk(sdk)

    def _rescan(self) -> None:
        root = self.state.install_root()

        def _done(sdks) -> None:
            self.state.set_hpm_sdks(sdks)
            self.page.log(f"先楫 sdk_env 探测完成：共发现 {len(sdks)} 套。")

        self.page.run_task("hpm_scan", "探测先楫 sdk_env", lambda c: detect_hpm_sdks(extra_roots=[root / "hpm_sdk_env"]), _done)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择先楫 sdk_env 根目录（含 hpm_sdk）", self.page.dialog_dir())
        if not chosen:
            return

        def _done(inst) -> None:
            if inst is None:
                self.page.warn("无效目录", f"在 {chosen} 下未找到 hpm_sdk 子目录。")
                return
            merged = [inst] + [s for s in self.state.hpm_sdks if s.root_dir.lower() != inst.root_dir.lower()]
            self.state.selected_hpm_sdk = inst
            self.state.set_hpm_sdks(merged, keep_manual=False)

        self.page.run_task("hpm_scan", "解析 sdk_env 目录", lambda c: inspect_hpm_sdk_dir(chosen, source="Manual"), _done)


class HpmTabBase(BasePage):
    """HPM 子页基类。"""

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)

    def _selected_sdk(self) -> Optional[HpmSdkInstallation]:
        return self.state.selected_hpm_sdk

    def _require_sdk(self) -> Optional[HpmSdkInstallation]:
        sdk = self._selected_sdk()
        if sdk is None:
            self.warn("提示", "请先在页面顶部选择 sdk_env。")
        return sdk

    def _pick_dir(self, edit: QLineEdit, title: str) -> None:
        chosen = QFileDialog.getExistingDirectory(self, title, self.dialog_dir(edit.text().strip()))
        if chosen:
            edit.setText(chosen)

    def _open_in_vscode(self, target: Path, *extra: Path) -> None:
        code = self.state.vscode().code_cmd
        if not code or not Path(code).is_file():
            self.warn("未找到 VS Code", "没有检测到 code.cmd，请手动用 VS Code 打开该文件夹。")
            return
        args = [str(target), *(str(x) for x in extra)]
        cmd = ["cmd.exe", "/c", code, *args] if code.lower().endswith(".cmd") else [code, *args]
        try:
            subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, close_fds=True, env=os.environ.copy())
        except OSError as exc:
            self.warn("打开失败", str(exc))

    def _show_text(self, title: str, text: str) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(900, 640)
        lay = QVBoxLayout(dlg)
        ed = QPlainTextEdit(text)
        ed.setReadOnly(True)
        ed.setStyleSheet(MONO_STYLE)
        lay.addWidget(ed)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.exec()


__all__ = ["PROBE_FROM_BOARD", "HpmSdkBar", "HpmTabBase", "board_choices", "probe_combo", "probe_label"]
