"""HPM 子页「已有 CMake 工程」：只生成 / 更新 .vscode 与 .clangd，不动工程源码。

以前这里沿用「新建工程」区域选的板卡和高级选项（两块界面隐式共享状态）；现在有自己的板卡、编译类型、下载器选择，
工程自带 boards/<板卡> 时自动选中它。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from core.hpm.board import BUILD_TYPE_DESC, HpmBoard, available_build_types, default_build_type, load_build_type_rules, load_yaml, str_list
from core.hpm.workspace import generate_hpm_vscode_project_config
from ui.common import AppContext, DropLineEdit, button_row, group, hint_label, option_checkbox
from ui.pages.hpm.common import HpmTabBase, board_choices, probe_combo, probe_label


class HpmExistingTab(HpmTabBase):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(hint_label("已经是 hpm_sdk CMake 工程（CMakeLists.txt 里有 find_package(hpm-sdk)）时用这里：生成或合并 VS Code 配置，已有任务与调试配置会保留。"))

        box = group("工程与目标")
        g = QGridLayout(box)
        self.ed_proj = DropLineEdit()
        self.ed_proj.setPlaceholderText("拖入或选择 HPM CMake 工程目录；工程自带 boards/ 板卡时自动使用")
        self.ed_proj.editingFinished.connect(self._on_project_changed)
        self.ed_proj.textChanged.connect(lambda _t: self._on_project_changed() if Path(_t).is_dir() else None)
        btn_proj = QPushButton("浏览工程...")
        btn_proj.clicked.connect(self._browse_proj)
        self.cb_board = QComboBox()
        self.cb_board.currentIndexChanged.connect(lambda _i: self._refresh_build_types())
        self.cb_build = QComboBox()
        self.cb_probe = probe_combo()
        self.ed_mono = QLineEdit()
        self.ed_mono.setPlaceholderText("可选：多板总仓根目录（合并写入总仓 .vscode/）")
        btn_mono = QPushButton("选总仓...")
        btn_mono.clicked.connect(lambda: self._pick_dir(self.ed_mono, "选择多板 Monorepo 总仓根目录"))
        self.ed_elf = QLineEdit("build/output/demo.elf")
        box_p, self.chk_portable = option_checkbox(
            "团队可共享模式（零盘符硬编码）",
            "仓库内只写 ${config:embedded.*} 占位符；每位成员在「VS Code 设置」页把 HPM 路径写入自己的全局 settings.json",
            False,
        )
        rows = [
            ("工程目录：", self.ed_proj, btn_proj),
            ("板卡：", self.cb_board, None),
            ("编译类型：", self.cb_build, None),
            ("调试下载器：", self.cb_probe, None),
            ("总仓根目录：", self.ed_mono, btn_mono),
            ("ELF 相对路径：", self.ed_elf, None),
        ]
        for r, (label, w, btn) in enumerate(rows):
            g.addWidget(QLabel(label), r, 0)
            if btn is None:
                g.addWidget(w, r, 1, 1, 2)
            else:
                g.addWidget(w, r, 1)
                g.addWidget(btn, r, 2)
        g.addWidget(box_p, len(rows), 0, 1, 3)
        g.setColumnStretch(1, 1)
        layout.addWidget(box)

        self.btn_gen = QPushButton("生成 HPM VS Code 配置")
        self.btn_gen.setObjectName("PrimaryBtn")
        self.btn_gen.clicked.connect(self._apply)
        layout.addWidget(button_row(self.btn_gen))
        layout.addWidget(
            hint_label("快捷键：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5），可在「VS Code 设置」页修改。RISC-V 调试需要 VS Code 插件 eclipse-cdt.cdt-gdb-vscode。")
        )
        layout.addStretch()
        self.state.hpm_sdk_selected.connect(self._populate_boards)
        self._populate_boards()

    # ------------------------------------------------------------------
    def set_project(self, path: str) -> None:
        """一键识别跳转过来时调用。"""
        self.ed_proj.setText(path)
        self._on_project_changed()

    def _browse_proj(self) -> None:
        sdk = self._selected_sdk()
        hint = self.ed_proj.text().strip() or (str(Path(sdk.hpm_sdk_base) / "samples") if sdk else "")
        chosen = QFileDialog.getExistingDirectory(self, "选择 HPM 工程目录", self.dialog_dir(hint))
        if chosen:
            self.set_project(chosen)

    def _on_project_changed(self) -> None:
        proj = self.ed_proj.text().strip()
        if proj == getattr(self, "_last_proj", None):
            return
        self._last_proj = proj
        self._populate_boards()

    def _populate_boards(self) -> None:
        sdk = self._selected_sdk()
        prev = self._board()
        self.cb_board.blockSignals(True)
        self.cb_board.clear()
        choices = board_choices(sdk, self.ed_proj.text().strip())
        for text, b in choices:
            self.cb_board.addItem(text, userData=b)
        if not choices:
            self.cb_board.addItem("先选择 sdk_env（评估板列表来自 hpm_sdk/boards）", userData=None)
        # 工程自带板卡优先，其次保持之前的选择
        own_board = bool(choices) and choices[0][0].startswith("[工程自带]")
        idx = 0
        if prev is not None and not own_board:
            idx = next((i for i, (_t, b) in enumerate(choices) if b.name == prev.name), 0)
        self.cb_board.setCurrentIndex(idx)
        self.cb_board.blockSignals(False)
        self._rules = load_build_type_rules(sdk.root_dir) if sdk else None
        self._refresh_build_types()

    def _board(self) -> HpmBoard | None:
        d = self.cb_board.currentData() if self.cb_board.count() else None
        return d if isinstance(d, HpmBoard) else None

    def _refresh_build_types(self) -> None:
        b, sdk, rules = self._board(), self._selected_sdk(), getattr(self, "_rules", None)
        prev = self.cb_build.currentData()
        self.cb_build.clear()
        if b is None or sdk is None or rules is None:
            self.cb_build.addItem("flash_xip — " + BUILD_TYPE_DESC["flash_xip"], userData="flash_xip")
            return
        proj = self.ed_proj.text().strip()
        app = Path(proj) / "app.yaml" if proj else None
        excluded = str_list(load_yaml(app).get("excluded_targets")) if app is not None and app.is_file() else []
        avail = available_build_types(b, rules, sdk.hpm_sdk_base, excluded)
        dft = default_build_type(b, rules, avail)
        for bt in avail:
            self.cb_build.addItem(f"{bt}{'（默认）' if bt == dft else ''} — {BUILD_TYPE_DESC.get(bt, '')}", userData=bt)
        want = prev if prev in avail else dft
        self.cb_build.setCurrentIndex(avail.index(want) if want in avail else 0)

    # ------------------------------------------------------------------
    def _apply(self) -> None:
        sdk = self._require_sdk()
        proj = self.ed_proj.text().strip()
        if sdk is None:
            return
        if not proj or not Path(proj).is_dir():
            self.warn("提示", "请先选择有效的 HPM 工程目录。")
            return
        board = self._board()
        if board is None:
            self.warn("提示", "所选 sdk_env 中没有找到板卡（hpm_sdk/boards）。")
            return
        mono = self.ed_mono.text().strip() or None
        ws = Path(mono) if mono else Path(proj)
        if not self.ask("确认写入 HPM 工程配置", f"将合并写入 {ws / '.vscode'} 与 {Path(proj) / '.clangd'}（已有任务与调试配置会保留，写入前自动备份）。继续？"):
            return
        build_type = self.cb_build.currentData() or "flash_xip"
        probe = probe_label(self.cb_probe)
        elf_rel = self.ed_elf.text().strip() or "build/output/demo.elf"
        portable = self.chk_portable.isChecked()
        mgr = self.backup_mgr

        def _done(files: dict) -> None:
            self.files_changed()
            msg = f"已生成 HPM VS Code 配置（{sdk.display_label}，BOARD={files['board']}，HPM_BUILD_TYPE={files['build_type']}）：\n" + "\n".join(
                f"- {k}: {v}" for k, v in files.items() if k in ("settings", "clangd", "tasks", "launch")
            )
            msg += "\n\n在 VS Code 里：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5）。首次编译会自动执行 CMake 配置。"
            if portable:
                msg += "\n\n[提示] 团队模式：请在「VS Code 设置」页勾选「写入本机工具路径变量」并应用，写入 embedded.hpmSdkBase 等变量。"
            self.log(msg.replace("\n", " | "))
            self.info("HPM 配置完成", msg)

        self.run_task(
            "project_write",
            "生成 HPM VS Code 配置",
            lambda c: generate_hpm_vscode_project_config(
                proj, sdk, board, probe, elf_rel, workspace_root=mono, portable_mode=portable, backup_mgr=mgr, build_type=build_type
            ),
            _done,
            [self.btn_gen],
        )


__all__ = ["HpmExistingTab"]
