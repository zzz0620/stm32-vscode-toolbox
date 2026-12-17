"""子页 5.4：先楫 HPM6750 等 RISC-V 芯片 VS Code 配置（替代 SES）与老 SES 工程接管。"""

from __future__ import annotations

from pathlib import Path

import os
import subprocess

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from core.hpm_board import (
    BUILD_TYPE_DESC,
    HpmBoard,
    HpmSample,
    available_build_types,
    create_hpm_project,
    default_build_type,
    list_hpm_boards,
    list_hpm_samples,
    load_build_type_rules,
    validate_project_name,
)
from core.proc import CREATE_NO_WINDOW
from core.hpm_support import (
    HPM_PROBES,
    HpmSdkInstallation,
    _load_yaml,
    _str_list,
    detect_hpm_sdks,
    detect_ses_installations,
    generate_hpm_vscode_project_config,
    generate_ses_clangd_and_compile_commands,
    generate_ses_vscode_tasks_and_launch,
    inspect_hpm_sdk_dir,
)

PROBE_FROM_BOARD = "按板卡默认（board yaml 的 openocd-probe）"
from core.project_verify import ProjectVerifyResult, verify_project_build_and_clangd
from ui.common import AppContext, BasePage, button_row, group, hint_label, option_checkbox
from ui.pages.cmake_tab import verify_message


class HpmTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(
            hint_label(
                "用 VS Code + CMake + Ninja + RISC-V GCC + 先楫 OpenOCD + clangd 替代 SEGGER Embedded Studio。"
                "配置只写入该工程（或总仓）的 .vscode/ 与 .clangd，不改动 STM32 全局设置。",
                "HintBlue",
            )
        )

        box = group("先楫 sdk_env 与 HPM CMake 工程配置")
        g = QGridLayout(box)
        self.cb_sdk = QComboBox()
        self.cb_sdk.currentIndexChanged.connect(self._on_sdk_changed)
        btn_rescan = QPushButton("重新探测")
        btn_rescan.clicked.connect(self._rescan)
        btn_pick = QPushButton("选 sdk_env...")
        btn_pick.clicked.connect(self._browse_sdk)
        self.lbl_sdk = hint_label("待探测本机先楫 sdk_env...")
        self.cb_chip = QComboBox()  # 板卡列表来自所选 SDK 的 hpm_sdk/boards
        self.cb_chip.currentIndexChanged.connect(self._on_board_changed)
        self.cb_build = QComboBox()
        self.lbl_board = hint_label("")
        self.cb_probe = QComboBox()
        self.cb_probe.addItems([PROBE_FROM_BOARD, *HPM_PROBES.keys()])
        self.ed_proj = QLineEdit()
        self.ed_proj.setPlaceholderText("选择 HPM CMake 工程根目录（含 CMakeLists.txt）")
        self.ed_proj.editingFinished.connect(self._refresh_build_types)
        btn_proj = QPushButton("浏览工程...")
        btn_proj.clicked.connect(self._browse_proj)
        self.ed_mono = QLineEdit()
        self.ed_mono.setPlaceholderText("可选：多板总仓根目录（合并写入总仓 .vscode/）")
        btn_mono = QPushButton("选总仓...")
        btn_mono.clicked.connect(lambda: self._pick_dir(self.ed_mono, "选择多板 Monorepo 总仓根目录"))
        self.ed_elf = QLineEdit("build/output/demo.elf")
        g.addWidget(QLabel("选择 sdk_env："), 0, 0)
        g.addWidget(self.cb_sdk, 0, 1, 1, 2)
        g.addWidget(button_row(btn_rescan, btn_pick), 1, 1, 1, 2)
        g.addWidget(QLabel("SDK 详情："), 2, 0)
        g.addWidget(self.lbl_sdk, 2, 1, 1, 2)
        g.addWidget(QLabel("目标板卡："), 3, 0)
        g.addWidget(self.cb_chip, 3, 1, 1, 2)
        g.addWidget(self.lbl_board, 4, 1, 1, 2)
        g.addWidget(QLabel("编译类型："), 5, 0)
        g.addWidget(self.cb_build, 5, 1, 1, 2)
        g.addWidget(QLabel("调试下载器："), 6, 0)
        g.addWidget(self.cb_probe, 6, 1, 1, 2)
        g.addWidget(QLabel("HPM 工程目录："), 7, 0)
        g.addWidget(self.ed_proj, 7, 1)
        g.addWidget(btn_proj, 7, 2)
        g.addWidget(QLabel("总仓根目录(可选)："), 8, 0)
        g.addWidget(self.ed_mono, 8, 1)
        g.addWidget(btn_mono, 8, 2)
        g.addWidget(QLabel("ELF 相对路径："), 9, 0)
        g.addWidget(self.ed_elf, 9, 1, 1, 2)
        g.setColumnStretch(1, 1)
        layout.addWidget(box)

        box_p, self.chk_portable = option_checkbox(
            "团队可共享模式（零盘符硬编码）",
            "仓库内只写 ${config:embedded.*} 占位符；每位成员在第 4 页把 HPM 路径写入自己的全局 settings.json",
            False,
        )
        layout.addWidget(box_p)
        self.btn_gen = QPushButton("生成 HPM VS Code 配置（settings + .clangd + tasks + launch）")
        self.btn_gen.setObjectName("PrimaryBtn")
        self.btn_gen.clicked.connect(self._apply_hpm)
        layout.addWidget(button_row(self.btn_gen))
        layout.addWidget(hint_label("RISC-V 芯片不使用 cortex-debug：请在 VS Code 安装 eclipse-cdt.cdt-gdb-vscode，按 F5 即可通过生成的 launch.json 调试。"))

        # ---------------- 新建工程（替代官方 start_gui 的 Generate） ----------------
        newbox = group("新建 HPM 工程（从 SDK 例程或空白模板创建，并直接生成 VS Code 配置）")
        ng = QGridLayout(newbox)
        ng.addWidget(
            hint_label("使用上方选择的 sdk_env、板卡、编译类型和下载器。例程列表按板卡 yaml 的 feature 与例程 app.yaml 的 dependency 筛选，规则与官方 start_gui 相同。"),
            0, 0, 1, 3,
        )
        self.cb_sample = QComboBox()
        self.cb_sample.setEditable(True)
        self.cb_sample.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_sample.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.cb_sample.completer().setCompletionMode(self.cb_sample.completer().CompletionMode.PopupCompletion)
        self.cb_sample.currentIndexChanged.connect(self._on_sample_changed)
        self.chk_all_samples = QCheckBox("显示该板卡不支持的例程")
        self.chk_all_samples.toggled.connect(lambda _v: self._fill_samples())
        self.lbl_sample = hint_label("")
        self.ed_new_name = QLineEdit()
        self.ed_new_name.setPlaceholderText("工程文件夹名（字母 / 数字 / 下划线 / 短横线）")
        self.ed_new_parent = QLineEdit()
        self.ed_new_parent.setPlaceholderText("新工程放在哪个文件夹下（路径越短越好，hpm_sdk 对长路径敏感）")
        btn_parent = QPushButton("选择位置...")
        btn_parent.clicked.connect(lambda: self._pick_dir(self.ed_new_parent, "选择新工程所在的文件夹"))
        ng.addWidget(QLabel("例程："), 1, 0)
        ng.addWidget(self.cb_sample, 1, 1)
        ng.addWidget(self.chk_all_samples, 1, 2)
        ng.addWidget(self.lbl_sample, 2, 1, 1, 2)
        ng.addWidget(QLabel("工程名："), 3, 0)
        ng.addWidget(self.ed_new_name, 3, 1, 1, 2)
        ng.addWidget(QLabel("存放位置："), 4, 0)
        ng.addWidget(self.ed_new_parent, 4, 1)
        ng.addWidget(btn_parent, 4, 2)
        self.btn_new = QPushButton("新建工程并生成 VS Code 配置")
        self.btn_new.setObjectName("PrimaryBtn")
        self.btn_new.clicked.connect(self._create_project)
        ng.addWidget(button_row(self.btn_new), 5, 0, 1, 3)
        ng.setColumnStretch(1, 1)
        layout.addWidget(newbox)
        self._samples: list[HpmSample] = []
        self._samples_key = ""

        ses = group("老 SES (.emProject) 零红线接管（方案 1：本机 compile_commands.json + 极简 .clangd）")
        sg = QGridLayout(ses)
        sg.addWidget(
            hint_label(
                "适用于必须继续用 emBuild 编译的老 SES 工程：自动提取源码 / 宏 / 头文件与本机 SES 标准库，"
                "生成 compile_commands.json（自动加入 .gitignore）和通用 .clangd。"
            ),
            0,
            0,
            1,
            3,
        )
        self.ed_emp = QLineEdit()
        self.ed_emp.setPlaceholderText("选择 SES 工程文件（*.emProject）")
        btn_emp = QPushButton("选择 .emProject...")
        btn_emp.clicked.connect(self._browse_emp)
        self.ed_ses_mono = QLineEdit()
        self.ed_ses_mono.setPlaceholderText("可选：多板总仓根目录")
        btn_ses_mono = QPushButton("选总仓...")
        btn_ses_mono.clicked.connect(lambda: self._pick_dir(self.ed_ses_mono, "选择多板 Monorepo 总仓根目录"))
        self.cb_ses = QComboBox()
        self.cb_ses.setEditable(True)
        self.cb_ses.addItem("正在后台探测 SES 安装目录...", userData="")
        self.cb_cfg = QComboBox()
        self.cb_cfg.addItems(["Debug", "Release"])
        sg.addWidget(QLabel(".emProject 文件："), 1, 0)
        sg.addWidget(self.ed_emp, 1, 1)
        sg.addWidget(btn_emp, 1, 2)
        sg.addWidget(QLabel("总仓根目录(可选)："), 2, 0)
        sg.addWidget(self.ed_ses_mono, 2, 1)
        sg.addWidget(btn_ses_mono, 2, 2)
        sg.addWidget(QLabel("本机 SES 目录："), 3, 0)
        sg.addWidget(self.cb_ses, 3, 1)
        sg.addWidget(self.cb_cfg, 3, 2)
        box_t, self.chk_ses_tasks = option_checkbox("同步生成/合并 tasks.json 与 launch.json", "无回显编译摘要 + 烧录任务 + CDT GDB 调试；保留已有条目", True)
        box_sp, self.chk_ses_portable = option_checkbox("团队可共享模式（零盘符硬编码）", "使用 ${config:embedded.seggerEmBuildPath} / ${config:embedded.riscvGdbPath}", True)
        sg.addWidget(box_t, 4, 0, 1, 3)
        sg.addWidget(box_sp, 5, 0, 1, 3)
        self.btn_ses = QPushButton("执行老 SES 方案 1")
        self.btn_ses.setObjectName("PrimaryBtn")
        self.btn_ses.clicked.connect(self._apply_ses)
        self.btn_ses_verify = QPushButton("一键试编 + clangd 零红线验收")
        self.btn_ses_verify.clicked.connect(self._verify_ses)
        sg.addWidget(button_row(self.btn_ses, self.btn_ses_verify), 6, 0, 1, 3)
        sg.setColumnStretch(1, 1)
        layout.addWidget(ses)
        layout.addStretch()

        self.state.hpm_sdks_changed.connect(self._populate_sdks)
        self._populate_sdks()
        self.run_task("ses_scan", "探测 SEGGER Embedded Studio 安装目录", lambda c: detect_ses_installations(), self._populate_ses)

    # ------------------------------------------------------------------
    def _populate_ses(self, items) -> None:
        current = self.cb_ses.currentText().strip()
        self.cb_ses.clear()
        for inst in items:
            self.cb_ses.addItem(inst.display_label, userData=inst.root_dir)
        if not items:
            self.cb_ses.addItem("未探测到 SES，可手填安装根目录", userData="")
        if items and not self.state.paths.segger_embuild:
            self.state.update_paths(segger_embuild=items[0].embuild_exe)
        if current and not current.startswith(("正在", "未探测")):
            self.cb_ses.setEditText(current)

    def _populate_sdks(self) -> None:
        self.cb_sdk.blockSignals(True)
        self.cb_sdk.clear()
        if not self.state.hpm_sdks:
            self.cb_sdk.addItem("未探测到先楫 sdk_env（可在第 3 页下载或手动选目录）", userData=None)
        for sdk in self.state.hpm_sdks:
            self.cb_sdk.addItem(sdk.display_label, userData=sdk)
        sel = self.state.selected_hpm_sdk
        if sel is not None:
            for i in range(self.cb_sdk.count()):
                d = self.cb_sdk.itemData(i)
                if isinstance(d, HpmSdkInstallation) and d.root_dir == sel.root_dir:
                    self.cb_sdk.setCurrentIndex(i)
        self.cb_sdk.blockSignals(False)
        self._on_sdk_changed(self.cb_sdk.currentIndex())

    def _selected_sdk(self) -> HpmSdkInstallation | None:
        d = self.cb_sdk.currentData()
        return d if isinstance(d, HpmSdkInstallation) else None

    def _on_sdk_changed(self, _idx: int) -> None:
        sdk = self._selected_sdk()
        self.state.selected_hpm_sdk = sdk
        self._populate_boards(sdk)
        if sdk is None:
            self.lbl_sdk.setText(f"未选中 sdk_env：可在「工具链与离线包」页下载官方版到 {self.state.install_root() / 'hpm_sdk_env'}。")
            return
        self.lbl_sdk.setText(
            f"版本：v{sdk.version or '未知'} | RISC-V GCC：{sdk.gcc_exe or '未找到'}\n"
            f"HPM OpenOCD：{sdk.openocd_exe or '未找到'} | 脚本：{sdk.openocd_scripts_dir or '未找到'}"
        )

    # ------------------------------------------------------------------
    # 板卡 / 编译类型（读 SDK 自带的 yaml，和官方 start_gui 同一套规则）
    def _populate_boards(self, sdk: HpmSdkInstallation | None) -> None:
        prev = self._selected_board()
        prev_name = prev.name if prev else "hpm6750evk2"
        self.cb_chip.blockSignals(True)
        self.cb_chip.clear()
        boards = list_hpm_boards(sdk.hpm_sdk_base) if sdk else []
        for b in boards:
            self.cb_chip.addItem(b.display_label, userData=b)
        if not boards:
            self.cb_chip.addItem("先选择 sdk_env（板卡列表来自 hpm_sdk/boards）", userData=None)
        idx = next((i for i, b in enumerate(boards) if b.name == prev_name), 0)
        self.cb_chip.setCurrentIndex(idx)
        self.cb_chip.blockSignals(False)
        self._rules = load_build_type_rules(sdk.root_dir) if sdk else None
        self._on_board_changed(idx)

    def _selected_board(self) -> HpmBoard | None:
        d = self.cb_chip.currentData() if self.cb_chip.count() else None
        return d if isinstance(d, HpmBoard) else None

    def _on_board_changed(self, _idx: int) -> None:
        b = self._selected_board()
        if b is None:
            self.lbl_board.setText("")
        else:
            ram = f"外部 RAM：{b.on_board_ram.upper()}" if b.on_board_ram else "无外部 RAM"
            self.lbl_board.setText(f"SoC {b.soc} | {ram} | OpenOCD：soc/{b.openocd_soc}.cfg + probes/{b.openocd_probe}.cfg")
        self._refresh_build_types()
        self._load_samples()

    # ------------------------------------------------------------------
    # 例程列表（扫描 400+ 个 app.yaml 约 1~2 秒，放到后台）
    def _load_samples(self) -> None:
        if not hasattr(self, "cb_sample"):
            return
        sdk, b = self._selected_sdk(), self._selected_board()
        key = f"{sdk.hpm_sdk_base if sdk else ''}|{b.name if b else ''}"
        if key == self._samples_key:
            return
        self._samples_key = key
        self._samples = []
        self._fill_samples()
        if sdk is None or b is None:
            return
        base = sdk.hpm_sdk_base

        def _done(items: list[HpmSample]) -> None:
            if key != self._samples_key:  # 期间又换了板卡 / SDK：丢弃旧结果，按当前选择重新读取
                self._samples_key = ""
                QTimer.singleShot(0, self._load_samples)
                return
            self._samples = items
            self._fill_samples()
            ok = sum(1 for s in items if s.supported)
            self.log(f"先楫例程：{b.name} 可用 {ok} / {len(items)} 个")

        self.cb_sample.clear()
        self.cb_sample.addItem("正在读取 SDK 例程列表...", userData=None)
        self.run_task("hpm_samples", "读取先楫 SDK 例程列表", lambda c: list_hpm_samples(base, b), _done)

    def _fill_samples(self) -> None:
        prev = self.cb_sample.currentData()
        prev_rel = prev.rel if isinstance(prev, HpmSample) else ("hello_world" if not self.cb_sample.count() else "")
        show_all = self.chk_all_samples.isChecked()
        self.cb_sample.blockSignals(True)
        self.cb_sample.clear()
        self.cb_sample.addItem("（空白工程：只有 main.c）", userData="blank")
        idx = 0
        for s in self._samples:
            if not s.supported and not show_all:
                continue
            label = s.name if s.supported else f"{s.name}  [不支持：{s.reason}]"
            self.cb_sample.addItem(label, userData=s)
            if s.rel == prev_rel or (not prev_rel and s.rel == "samples/hello_world"):
                idx = self.cb_sample.count() - 1
        self.cb_sample.setCurrentIndex(idx)
        self.cb_sample.blockSignals(False)
        self._on_sample_changed(idx)

    def _selected_sample(self) -> HpmSample | None:
        d = self.cb_sample.currentData()
        return d if isinstance(d, HpmSample) else None

    def _on_sample_changed(self, _idx: int) -> None:
        s = self._selected_sample()
        if s is None:
            self.lbl_sample.setText("空白工程：CMakeLists.txt + src/main.c（调用 board_init），适合从零写自己的代码。")
            name = "my_hpm_app"
        else:
            extra = "；双核例程，会连同 core1 一起复制，core0 编译时自动构建 core1" if s.linked_project else ""
            self.lbl_sample.setText(f"来源：hpm_sdk/{s.rel}{extra}" + (f"\n[注意] {s.reason}" if not s.supported else ""))
            name = Path(s.rel).name if Path(s.rel).name not in ("core0", "core1") else Path(s.rel).parent.name
        cur = self.ed_new_name.text().strip()
        if not cur or cur == getattr(self, "_auto_name", ""):
            self.ed_new_name.setText(name)
        self._auto_name = name

    def _refresh_build_types(self) -> None:
        b = self._selected_board()
        sdk = self._selected_sdk()
        prev = self.cb_build.currentData()
        self.cb_build.clear()
        rules = getattr(self, "_rules", None)
        if b is None or sdk is None or rules is None:
            self.cb_build.addItem("flash_xip — " + BUILD_TYPE_DESC["flash_xip"], userData="flash_xip")
            return
        proj = self.ed_proj.text().strip()
        excluded = _str_list(_load_yaml(Path(proj) / "app.yaml").get("excluded_targets")) if proj and (Path(proj) / "app.yaml").is_file() else []
        avail = available_build_types(b, rules, sdk.hpm_sdk_base, excluded)
        dft = default_build_type(b, rules, avail)
        for bt in avail:
            tag = "（默认）" if bt == dft else ""
            self.cb_build.addItem(f"{bt}{tag} — {BUILD_TYPE_DESC.get(bt, '')}", userData=bt)
        want = prev if prev in avail else dft
        self.cb_build.setCurrentIndex(max(0, avail.index(want) if want in avail else 0))

    def _probe_label(self) -> str:
        t = self.cb_probe.currentText()
        return "" if t == PROBE_FROM_BOARD else t

    def _rescan(self) -> None:
        root = self.state.install_root()
        self.run_task("hpm_scan", "探测先楫 sdk_env", lambda c: detect_hpm_sdks(extra_roots=[root / "hpm_sdk_env"]), self._rescan_done)

    def _rescan_done(self, sdks) -> None:
        self.state.set_hpm_sdks(sdks)
        self.log(f"先楫 sdk_env 探测完成：共发现 {len(sdks)} 套。")

    def _browse_sdk(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择先楫 sdk_env 根目录（含 hpm_sdk）", self.dialog_dir())
        if not chosen:
            return

        def _done(inst) -> None:
            if inst is None:
                self.warn("无效目录", f"在 {chosen} 下未找到 hpm_sdk 子目录。")
                return
            merged = [inst] + [s for s in self.state.hpm_sdks if s.root_dir.lower() != inst.root_dir.lower()]
            self.state.selected_hpm_sdk = inst
            self.state.set_hpm_sdks(merged, keep_manual=False)

        self.run_task("hpm_scan", "解析 sdk_env 目录", lambda c: inspect_hpm_sdk_dir(chosen, source="Manual"), _done)

    def _pick_dir(self, edit: QLineEdit, title: str) -> None:
        chosen = QFileDialog.getExistingDirectory(self, title, self.dialog_dir(edit.text().strip()))
        if chosen:
            edit.setText(chosen)

    def _browse_proj(self) -> None:
        sdk = self._selected_sdk()
        hint = str(Path(sdk.hpm_sdk_base) / "samples") if sdk else ""
        chosen = QFileDialog.getExistingDirectory(self, "选择 HPM 工程目录", self.dialog_dir(self.ed_proj.text().strip() or hint))
        if chosen:
            self.ed_proj.setText(chosen)
            self._refresh_build_types()

    def _browse_emp(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 SEGGER Embedded Studio 工程文件", self.dialog_dir(self.ed_emp.text().strip()), "SES Project (*.emProject)")
        if chosen:
            self.ed_emp.setText(chosen)

    def _ses_root(self) -> str:
        txt = self.cb_ses.currentText().strip()
        idx = self.cb_ses.currentIndex()
        if idx >= 0 and txt == self.cb_ses.itemText(idx):
            data = self.cb_ses.itemData(idx)
            if data and Path(str(data)).is_dir():
                return str(data)
        return txt if txt and Path(txt).is_dir() else ""

    # ------------------------------------------------------------------
    def _apply_hpm(self) -> None:
        sdk = self._selected_sdk()
        proj = self.ed_proj.text().strip()
        if sdk is None:
            self.warn("提示", "请先探测或选择有效的先楫 sdk_env 目录。")
            return
        if not proj or not Path(proj).is_dir():
            self.warn("提示", "请先选择有效的 HPM 工程目录。")
            return
        mono = self.ed_mono.text().strip() or None
        ws = Path(mono) if mono else Path(proj)
        if not self.ask("确认写入 HPM 工程配置", f"将合并写入 {ws / '.vscode'} 与 {Path(proj) / '.clangd'}（已有任务与调试配置会保留，写入前自动备份）。继续？"):
            return
        board = self._selected_board()
        if board is None:
            self.warn("提示", "所选 sdk_env 中没有找到板卡（hpm_sdk/boards）。")
            return
        build_type = self.cb_build.currentData() or "flash_xip"
        probe = self._probe_label()
        elf_rel = self.ed_elf.text().strip() or "build/output/demo.elf"
        portable = self.chk_portable.isChecked()
        mgr = self.backup_mgr

        def _done(files: dict) -> None:
            self.files_changed()
            msg = f"已生成 HPM VS Code 配置（{sdk.display_label}，BOARD={files['board']}，HPM_BUILD_TYPE={files['build_type']}）：\n" + "\n".join(
                f"- {k}: {v}" for k, v in files.items() if k in ("settings", "clangd", "tasks", "launch")
            )
            msg += "\n\n在 VS Code 按 Ctrl+Shift+B 编译（首次会自动执行 CMake 配置），F5 调试。"
            if portable:
                msg += "\n\n[提示] 团队模式：请在第 4 页勾选「写入本机工具路径变量」并应用，写入 embedded.hpmSdkBase 等变量。"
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

    def _create_project(self) -> None:
        sdk, board = self._selected_sdk(), self._selected_board()
        if sdk is None or board is None:
            self.warn("提示", "请先在上方选择 sdk_env 和板卡。")
            return
        if self.cb_sample.currentData() is None:
            self.info("提示", "例程列表还在读取中，请稍候。")
            return
        sample = self._selected_sample()
        try:
            name = validate_project_name(self.ed_new_name.text())
        except ValueError as exc:
            self.warn("工程名不合法", str(exc))
            return
        parent = self.ed_new_parent.text().strip()
        if not parent or not Path(parent).is_dir():
            self.warn("提示", "请选择新工程的存放位置（已存在的文件夹）。")
            return
        dest = Path(parent) / name
        if dest.exists() and any(dest.iterdir()):
            self.warn("目录已存在", f"{dest} 已存在且不为空，请换一个工程名。")
            return
        mono = self.ed_mono.text().strip() or None
        if mono:
            try:
                Path(parent).resolve().relative_to(Path(mono).resolve())
            except ValueError:
                self.warn("位置不在总仓内", f"填写了总仓根目录 {mono}，新工程也必须放在总仓里面；不用总仓时请清空该栏。")
                return
        if sample is not None and not sample.supported:
            if not self.ask("例程可能不支持该板卡", f"{sample.name}：{sample.reason}\n\n仍然创建？", danger=True):
                return
        # 编译类型要同时满足板卡与例程 app.yaml 的 excluded_targets
        rules = getattr(self, "_rules", None)
        build_type = self.cb_build.currentData() or "flash_xip"
        if rules is not None:
            avail = available_build_types(board, rules, sdk.hpm_sdk_base, sample.excluded_targets if sample else [])
            if build_type not in avail:
                build_type = default_build_type(board, rules, avail)
        src = f"hpm_sdk/{sample.rel}" if sample else "空白模板"
        if not self.ask("确认新建工程", f"将从 {src} 创建：\n{dest}\n\n板卡 {board.name}，编译类型 {build_type}，并生成 .vscode 与 .clangd。继续？"):
            return
        probe = self._probe_label()
        portable = self.chk_portable.isChecked()
        mgr = self.backup_mgr

        def _task(c):
            proj = create_hpm_project(sdk.hpm_sdk_base, parent, name, sample)
            c.check_cancel()
            files = generate_hpm_vscode_project_config(
                proj, sdk, board, probe, workspace_root=mono, portable_mode=portable, backup_mgr=mgr, build_type=build_type
            )
            return proj, files

        def _done(payload) -> None:
            proj, files = payload
            self.files_changed()
            self.ed_proj.setText(str(proj))
            self._refresh_build_types()
            self.log(f"已新建 HPM 工程：{proj}（BOARD={files['board']}，HPM_BUILD_TYPE={files['build_type']}）")
            ws = Path(mono) if mono else proj  # .vscode 写在 CMake 工程目录（双核例程是 core0）
            if self.ask(
                "新建完成",
                f"工程已创建：{proj}\n\n用 VS Code 打开后按 Ctrl+Shift+B 编译（首次会自动执行 CMake 配置），F5 调试，F8 烧录。\n\n现在用 VS Code 打开 {ws} 吗？",
            ):
                self._open_in_vscode(ws)

        self.run_task("project_write", "新建 HPM 工程", _task, _done, [self.btn_new])

    def _open_in_vscode(self, folder: Path) -> None:
        code = self.state.vscode().code_cmd
        if not code or not Path(code).is_file():
            self.warn("未找到 VS Code", "没有检测到 code.cmd，请手动用 VS Code 打开该文件夹。")
            return
        cmd = ["cmd.exe", "/c", code, str(folder)] if code.lower().endswith(".cmd") else [code, str(folder)]
        try:
            subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, close_fds=True, env=os.environ.copy())
        except OSError as exc:
            self.warn("打开失败", str(exc))

    def _apply_ses(self) -> None:
        emp = self.ed_emp.text().strip()
        if not emp or not Path(emp).is_file():
            self.warn("提示", "请先选择有效的 .emProject 文件。")
            return
        ses_root = self._ses_root()
        cfg = self.cb_cfg.currentText().strip() or "Debug"
        mono = self.ed_ses_mono.text().strip() or None
        portable = self.chk_ses_portable.isChecked()
        gen_tasks = self.chk_ses_tasks.isChecked()
        if not self.ask("确认写入 SES 工程文件", f"将在 {Path(emp).parent} 写入 compile_commands.json / .clangd / .gitignore" + ("，并合并 .vscode/tasks.json 与 launch.json" if gen_tasks else "") + "（写入前自动备份）。继续？"):
            return
        board = self._selected_board()
        chip_key = board if board is not None else "HPM6750 (双核 / EVK2)"
        probe = self._probe_label()
        sdk = self._selected_sdk()
        mgr = self.backup_mgr

        def _task(c):
            res = generate_ses_clangd_and_compile_commands(emp, ses_root, cfg, ensure_gitignore=True, backup_mgr=mgr)
            tl = None
            if gen_tasks:
                tl = generate_ses_vscode_tasks_and_launch(emp, ses_root, sdk, chip_key, probe, cfg, workspace_dir=mono, portable_mode=portable, backup_mgr=mgr)
            return res, tl

        def _done(payload) -> None:
            res, tl = payload
            self.files_changed()
            extra = f"\n- tasks.json：{tl['tasks']}\n- launch.json：{tl['launch']}" if tl else ""
            unresolved = res.get("unresolved") or []
            warn = f"\n\n[注意] {len(unresolved)} 个条目含无法展开的 $(宏)，已跳过：\n" + "\n".join(unresolved[:8]) if unresolved else ""
            msg = (
                f"- compile_commands.json：{res['compile_commands']}（{res['source_count']} 源文件 / {res['include_count']} 头目录 / {res['define_count']} 宏）\n"
                f"- .clangd：{res['clangd']}\n- SES 标准库头文件：{res['ses_include'] or '未检测到'}\n"
                f"- .gitignore：{'已追加 compile_commands.json' if res['gitignore_updated'] else '已包含'}{extra}{warn}\n\n"
                "回到 VS Code 运行「clangd: Restart language server」即可生效。"
            )
            self.log(f"SES 方案 1 完成：{res['compile_commands']} ({res['source_count']} 源码)")
            self.info("生成完成", msg)

        self.run_task("project_write", "老 SES 方案 1", _task, _done, [self.btn_ses])

    def _verify_ses(self) -> None:
        emp = self.ed_emp.text().strip()
        if not emp or not Path(emp).is_file():
            self.warn("提示", "请先选择有效的 .emProject 文件。")
            return
        ses_root = self._ses_root()
        embuild = str(Path(ses_root) / "bin" / "emBuild.exe") if ses_root and (Path(ses_root) / "bin" / "emBuild.exe").is_file() else self.state.paths.segger_embuild
        clangd = self.state.paths.clangd
        cfg = self.cb_cfg.currentText().strip() or "Debug"

        def _done(res: ProjectVerifyResult) -> None:
            self.log(f"SES 验收：{res.build_summary} | clangd={res.clangd_error_count} errors")
            self.info("SES 试编与 clangd 验收结果", verify_message(res, "SES 编译"))

        self.run_task(
            "build",
            "SES 试编 + clangd 零红线验收",
            lambda c: verify_project_build_and_clangd(
                Path(emp).parent, clangd_path=clangd, emproject_path=emp, ses_embuild_path=embuild, cmake_preset=cfg, log_cb=c.log, cancel=c.cancel
            ),
            _done,
            [self.btn_ses_verify],
        )


__all__ = ["HpmTab"]
