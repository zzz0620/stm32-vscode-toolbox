"""导航页「VS Code 设置」：核心工具路径、全局 settings.json 体感配置、统一快捷键与战队预设。"""

from __future__ import annotations

from dataclasses import asdict

from PySide6.QtCore import QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QKeySequenceEdit,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.vscode_config import (
    SETTINGS_OPTION_META,
    SettingsOptions,
    TeamPreset,
    ToolchainPathHints,
    apply_vscode_settings,
    export_team_preset,
    import_team_preset,
    inspect_settings_status,
    preview_settings_changes,
)
from core.keybind import ACTIONS, apply_keys, current_keys, display_key, extension_keybindings, find_conflicts, qt_to_vscode, status_lines, vscode_to_qt
from ui.app_state import TOOL_PATH_FIELDS
from ui.common import MONO_STYLE, AppContext, BasePage, button_row, group, hint_label, title_label, wrap_scroll

_qt_seq = vscode_to_qt


_PATH_ROWS = [
    ("clangd", "clangd.path：", ""),
    ("ninja", "CMAKE_MAKE_PROGRAM (ninja)：", ""),
    ("openocd", "cortex-debug.openocdPath：", ""),
    ("arm_bin", "arm-none-eabi bin 目录：", ""),
    ("segger_embuild", "embedded.seggerEmBuildPath：", "可选：HPM SES 工程使用"),
    ("riscv_gdb", "embedded.riscvGdbPath：", "可选：HPM 调试使用"),
    ("default_svd", "embedded.defaultSvdPath：", "可选：团队共享模式 SVD"),
]


class VSCodeConfigPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        outer.addWidget(wrap_scroll(body))
        layout = QVBoxLayout(body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)
        layout.addWidget(title_label("VS Code 体感配置、统一快捷键与战队预设"))

        path_box = group("核心工具路径（体检自动填充，可手动修改；其余页面统一读取这里的值）")
        pform = QFormLayout(path_box)
        self.path_edits: dict[str, QLineEdit] = {}
        for key, label, placeholder in _PATH_ROWS:
            ed = QLineEdit()
            if placeholder:
                ed.setPlaceholderText(placeholder)
            ed.editingFinished.connect(lambda k=key, e=ed: self.state.update_paths(**{k: e.text().strip()}))
            ed.textEdited.connect(lambda _t: self._schedule_preview())
            pform.addRow(label, ed)
            self.path_edits[key] = ed
        layout.addWidget(path_box)

        opts_box = group("全局 settings.json 体感配置（每项附实际效果与当前状态，严格保留无关字段与注释）")
        ol = QVBoxLayout(opts_box)
        self._checks: dict[str, QCheckBox] = {}
        self._status: dict[str, QLabel] = {}
        for field_name, heading, effect in SETTINGS_OPTION_META:
            row = QWidget()
            rv = QVBoxLayout(row)
            rv.setContentsMargins(0, 0, 0, 2)
            rv.setSpacing(1)
            top = QHBoxLayout()
            chk = QCheckBox(heading)
            chk.setChecked(True)
            chk.toggled.connect(lambda _v: self._schedule_preview())
            st = QLabel("检测中")
            st.setStyleSheet("font-size: 8.5pt; color: #57606A;")
            top.addWidget(chk, stretch=1)
            top.addWidget(st)
            rv.addLayout(top)
            eff = hint_label(effect)
            eff.setStyleSheet("padding-left: 20px; font-size: 8.5pt;")
            rv.addWidget(eff)
            ol.addWidget(row)
            self._checks[field_name] = chk
            self._status[field_name] = st
        self.btn_apply = QPushButton("应用勾选配置到全局 settings.json（自动备份）")
        self.btn_apply.setObjectName("PrimaryBtn")
        self.btn_apply.clicked.connect(self._apply_settings)
        btn_refresh = QPushButton("刷新现状与预览")
        btn_refresh.clicked.connect(self.refresh_preview)
        ol.addWidget(button_row(self.btn_apply, btn_refresh))
        layout.addWidget(opts_box)

        preview_box = group("应用前变更预览")
        pl = QVBoxLayout(preview_box)
        self.txt_preview = QPlainTextEdit()
        self.txt_preview.setReadOnly(True)
        self.txt_preview.setStyleSheet(MONO_STYLE)
        self.txt_preview.setMinimumHeight(180)
        pl.addWidget(self.txt_preview)
        layout.addWidget(preview_box)

        kb_box = group("统一快捷键（STM32 与 HPM 工程通用，可改键，自动检查冲突）")
        kv = QVBoxLayout(kb_box)
        kv.addWidget(
            hint_label(
                "三个功能对所有工具箱生成的工程都有效：编译 = 运行默认编译任务；编译并烧录 = 运行工程里的「编译并烧录」任务"
                "（STM32 用下面选的下载器，HPM 用板卡配置的下载器）；编译 + 烧录 + 调试 = 开始调试（先编译，连接后下载程序）。"
                "点按键框后直接按下想用的组合键。"
            )
        )
        kg = QGridLayout()
        self.key_edits: dict[str, QKeySequenceEdit] = {}
        self.key_status: dict[str, QLabel] = {}
        for row, (name, act) in enumerate(ACTIONS.items()):
            ed = QKeySequenceEdit()
            ed.setMaximumSequenceLength(1)
            ed.editingFinished.connect(self._check_keys)
            btn = QPushButton("默认")
            btn.setToolTip(f"恢复为 {display_key(act.default_key)}")
            btn.clicked.connect(lambda _c=False, n=name: self._set_key(n, ACTIONS[n].default_key))
            st = hint_label("")
            kg.addWidget(QLabel(f"{act.title}："), row * 2, 0)
            kg.addWidget(ed, row * 2, 1)
            kg.addWidget(btn, row * 2, 2)
            kg.addWidget(st, row * 2 + 1, 1, 1, 2)
            self.key_edits[name] = ed
            self.key_status[name] = st
        kg.setColumnStretch(1, 1)
        kv.addLayout(kg)
        prow = QHBoxLayout()
        prow.addWidget(QLabel("STM32「编译并烧录」默认下载器："))
        self.cb_probe = QComboBox()
        self.cb_probe.addItems(["DAP-Link", "ST-Link"])
        prow.addWidget(self.cb_probe)
        prow.addStretch()
        kv.addLayout(prow)
        self.lbl_kb = hint_label("当前绑定状态：待检测")
        kv.addWidget(self.lbl_kb)
        self.btn_keys = QPushButton("应用快捷键（写入 keybindings.json，自动备份）")
        self.btn_keys.setObjectName("PrimaryBtn")
        self.btn_keys.clicked.connect(self._apply_keys)
        btn_def = QPushButton("全部恢复默认（F7 / F8 / F5）")
        btn_def.clicked.connect(lambda: [self._set_key(n, a.default_key) for n, a in ACTIONS.items()])
        kv.addWidget(button_row(self.btn_keys, btn_def))
        kv.addWidget(hint_label("已有工程需要在工程页重新「生成 VS Code 配置」一次，才会有「编译并烧录」任务和 HPM 调试时下载程序。"))
        layout.addWidget(kb_box)
        self._keys_loaded = False

        preset_box = group("战队标准预设（导入 / 导出 .json，不含任何密钥）")
        pv = QVBoxLayout(preset_box)
        self.ed_preset = QLineEdit("STM32-Team-Standard")
        btn_exp = QPushButton("导出战队预设 (.json)")
        btn_exp.clicked.connect(self._export_preset)
        btn_imp = QPushButton("导入战队预设 (.json)")
        btn_imp.clicked.connect(self._import_preset)
        pv.addWidget(QLabel("预设名称："))
        pv.addWidget(self.ed_preset)
        pv.addWidget(button_row(btn_exp, btn_imp))
        layout.addWidget(preset_box)
        layout.addStretch()

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(350)
        self._preview_timer.timeout.connect(self.refresh_preview)

        self.state.paths_changed.connect(self._sync_paths_from_state)
        self.state.probe_detected.connect(lambda p: self.cb_probe.setCurrentText("ST-Link" if p == "stlink" else "DAP-Link"))
        self.state.hpm_sdks_changed.connect(self._schedule_preview)

    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self._commit_all_paths()
        self.refresh_preview()

    def _sync_paths_from_state(self) -> None:
        for key in TOOL_PATH_FIELDS:
            ed = self.path_edits.get(key)
            val = getattr(self.state.paths, key)
            if ed is not None and ed.text().strip() != val and not ed.hasFocus():
                ed.setText(val)
        self._schedule_preview()

    def _commit_all_paths(self) -> None:
        self.state.update_paths(**{k: e.text().strip() for k, e in self.path_edits.items()})

    def _schedule_preview(self) -> None:
        self._preview_timer.start()

    def _options(self) -> SettingsOptions:
        return SettingsOptions(**{k: c.isChecked() for k, c in self._checks.items()})

    def _hints(self) -> ToolchainPathHints:
        p = {k: e.text().strip() for k, e in self.path_edits.items()}
        sdk = self.state.current_hpm_sdk()
        svd = p["default_svd"]
        from pathlib import Path

        svd_dir = str(Path(svd).parent) if svd else str(self.state.install_root() / "svd")
        return ToolchainPathHints(
            clangd_path=p["clangd"],
            ninja_path=p["ninja"],
            openocd_path=p["openocd"],
            arm_gcc_bin_dir=p["arm_bin"],
            segger_embuild_path=p["segger_embuild"],
            riscv_gdb_path=p["riscv_gdb"],
            default_svd_path=svd,
            svd_dir=svd_dir,
            hpm_openocd_path=sdk.openocd_exe if sdk else "",
            hpm_openocd_scripts_dir=sdk.openocd_scripts_dir if sdk else "",
            hpm_sdk_base=sdk.hpm_sdk_base if sdk else "",
            riscv_toolchain_dir=sdk.toolchain_dir if sdk else "",
            hpm_ninja_path=sdk.ninja_exe if sdk else "",
        )

    def refresh_preview(self) -> None:
        vc = self.state.vscode()
        hints = self._hints()
        colors = {"applied": "#1A7F37", "partial": "#9A6700", "unset": "#57606A"}
        for name, (st, label) in inspect_settings_status(vc.settings_json, hints).items():
            lbl = self._status.get(name)
            if lbl is not None:
                lbl.setStyleSheet(f"font-size: 8.5pt; font-weight: 600; color: {colors.get(st, '#57606A')};")
                lbl.setText(f"[{label}]")
        self.txt_preview.setPlainText("\n".join(preview_settings_changes(vc.settings_json, self._options(), hints)))
        self.lbl_kb.setText("当前 keybindings.json：" + "；".join(status_lines(vc.keybindings_json)))
        if not self._keys_loaded:
            cur = current_keys(vc.keybindings_json)
            for n, ed in self.key_edits.items():
                ed.blockSignals(True)
                ed.setKeySequence(QKeySequence(_qt_seq(cur.get(n) or ACTIONS[n].default_key)))
                ed.blockSignals(False)
            self._keys_loaded = True
            self._check_keys()

    def _apply_settings(self) -> None:
        self._commit_all_paths()
        vc = self.state.vscode()
        opts, hints = self._options(), self._hints()
        lines = preview_settings_changes(vc.settings_json, opts, hints)
        changes = [ln for ln in lines if ln.startswith(("[新增]", "[更新]"))]
        if not changes:
            self.info("无需修改", "勾选的配置都已是推荐值，没有需要写入的内容。")
            return
        note = "\n".join(ln for ln in lines if ln.startswith(("[注意]", "[格式]", "[安全保留]")))
        if not self.ask("确认写入全局 settings.json", f"将修改 {vc.settings_json}：\n\n" + "\n".join(changes[:20]) + f"\n\n{note}\n\n写入前会自动备份，可在「备份回滚」页还原。"):
            return
        try:
            snap_id, keys, kept = apply_vscode_settings(vc.settings_json, opts, hints, self.backup_mgr)
        except Exception as exc:
            self.log(f"[ERROR] 写入 settings.json 失败：{type(exc).__name__}: {exc}")
            self.warn("写入失败", str(exc))
            return
        self.files_changed()
        self.refresh_preview()
        self.log(f"已更新 settings.json（快照 {snap_id}，{len(keys)} 项：{', '.join(keys)}）")
        tail = "原有注释与排版已保留。" if kept else "注意：原文件结构特殊，已整文件重写，注释未能保留（原文件在快照中）。"
        self.info("配置成功", f"已写入 {vc.settings_json}\n快照：{snap_id}\n更新键数：{len(keys)}\n{tail}")

    # ------------------------------------------------------------------
    # 快捷键
    def _set_key(self, name: str, key: str) -> None:
        self.key_edits[name].setKeySequence(QKeySequence(_qt_seq(key)))
        self._check_keys()

    def _chosen_keys(self) -> dict[str, str]:
        return {n: qt_to_vscode(ed.keySequence().toString(QKeySequence.SequenceFormat.PortableText)) for n, ed in self.key_edits.items()}

    def _check_keys(self) -> bool:
        """逐项检查冲突并显示；返回是否全部可用（只有可覆盖的冲突也算可用）。"""
        vc = self.state.vscode()
        keys = self._chosen_keys()
        ext = extension_keybindings(vc.extensions_dir)
        ok_all = True
        for n, k in keys.items():
            lbl = self.key_status[n]
            if not k:
                lbl.setText("✘ 请按下一个按键")
                lbl.setStyleSheet("color: #CF222E;")
                ok_all = False
                continue
            try:
                cs = find_conflicts(k, n, vc.keybindings_json, "", keys, ext)
            except ValueError as exc:
                lbl.setText(f"✘ {exc}")
                lbl.setStyleSheet("color: #CF222E;")
                ok_all = False
                continue
            blocks = [c for c in cs if c.level == "block"]
            if blocks:
                ok_all = False
                lbl.setText("不能使用：" + "；".join(c.text for c in blocks))
                lbl.setStyleSheet("color: #CF222E;")
            elif cs:
                lbl.setText("可用，会覆盖：" + "；".join(c.text for c in cs))
                lbl.setStyleSheet("color: #9A6700;")
            else:
                builtin = " VS Code 自带，无需写入" if k == ACTIONS[n].builtin_key else ""
                lbl.setText(f"✔ {display_key(k)} 没有冲突{builtin}")
                lbl.setStyleSheet("color: #1A7F37;")
        return ok_all

    def _apply_keys(self) -> None:
        vc = self.state.vscode()
        keys = self._chosen_keys()
        if not self._check_keys():
            self.warn("快捷键有冲突", "请先把标红的按键换成别的组合。")
            return
        ext = extension_keybindings(vc.extensions_dir)
        overrides = []
        for n, k in keys.items():
            overrides += [f"{ACTIONS[n].title}（{display_key(k)}）{c.text}" for c in find_conflicts(k, n, vc.keybindings_json, "", keys, ext) if c.level == "override"]
        summary = "\n".join(f"{ACTIONS[n].title}：{display_key(k)}" for n, k in keys.items())
        warn = ("\n\n这些键原来的功能会被覆盖：\n" + "\n".join(overrides)) if overrides else ""
        if not self.ask("确认修改 keybindings.json", f"将在 {vc.keybindings_json} 中设置：\n\n{summary}{warn}\n\n工具箱以前写的同类绑定会先移除；写入前自动备份。继续？"):
            return
        try:
            snap_id, msgs, kept = apply_keys(vc.keybindings_json, keys, self.backup_mgr, vc.extensions_dir)
        except Exception as exc:
            self.log(f"[ERROR] 写入 keybindings.json 失败：{type(exc).__name__}: {exc}")
            self.warn("写入失败", str(exc))
            return
        for msg in msgs:
            self.log(f"快捷键：{msg}")
        self.files_changed()
        self.refresh_preview()
        extra = "" if kept else "\n注意：原文件结构特殊，已整文件重写，注释未能保留。"
        self.info("快捷键已更新", f"快照：{snap_id}\n\n" + "\n".join(msgs) + extra + "\n\nVS Code 会自动加载，无需重启。")

    def _export_preset(self) -> None:
        default = self.documents_dir() / f"{self.ed_preset.text().strip() or 'team_preset'}.json"
        dest, _ = QFileDialog.getSaveFileName(self, "导出战队标准预设", str(default), "JSON (*.json)")
        if not dest:
            return
        d = self.state.download
        preset = TeamPreset(
            preset_name=self.ed_preset.text().strip() or "STM32-Team-Standard",
            tools_root=d.install_root,
            proxy_enabled=d.proxy_enabled,
            proxy_url=d.proxy_url,
            probe_type="stlink" if self.cb_probe.currentText() == "ST-Link" else "cmsis-dap",
            settings_options=asdict(self._options()),
        )
        try:
            export_team_preset(preset, dest)
        except OSError as exc:
            self.warn("导出失败", str(exc))
            return
        self.log(f"已导出战队预设：{dest}")
        self.info("导出成功", f"预设已保存至：\n{dest}")

    def _import_preset(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "导入战队标准预设", str(self.documents_dir()), "JSON (*.json)")
        if not src:
            return
        try:
            preset = import_team_preset(src)
        except Exception as exc:
            self.warn("导入失败", f"{type(exc).__name__}: {exc}")
            return
        self.ed_preset.setText(preset.preset_name)
        self.state.update_download(install_root=preset.tools_root, proxy_enabled=preset.proxy_enabled, proxy_url=preset.proxy_url)
        self.cb_probe.setCurrentText("ST-Link" if preset.probe_type == "stlink" else "DAP-Link")
        for k, chk in self._checks.items():
            chk.blockSignals(True)
            chk.setChecked(bool(preset.settings_options.get(k, True)))
            chk.blockSignals(False)
        self.refresh_preview()
        self.log(f"已导入战队预设：{preset.preset_name}（{src}）")
        self.info("导入成功", f"已加载预设「{preset.preset_name}」，点击对应「应用」按钮才会写入。")


__all__ = ["VSCodeConfigPage"]
