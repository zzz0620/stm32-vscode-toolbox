"""子页 5.4：先楫 HPM6750 等 RISC-V 芯片 VS Code 配置（替代 SES）与老 SES 工程接管。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from core.hpm_board import (
    BUILD_TYPE_DESC,
    HpmBoard,
    HpmSample,
    available_build_types,
    default_build_type,
    list_hpm_boards,
    list_hpm_samples,
    load_build_type_rules,
    validate_project_name,
)
from core.hpm_board_lib import (
    PINMUX_EXTENSION_ID,
    apply_hpmpc,
    board_hpmpc,
    create_board_from_sdk,
    find_board_dirs,
    import_board_dir,
    library_dir,
    list_library_boards,
    load_prefs,
    preview_apply_hpmpc,
    save_prefs,
    unique_board_name,
)
from core.hpm_project import MIDDLEWARES, create_project, find_ses_main_project, plan_team_template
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
from core.proc import CREATE_NO_WINDOW
from core.project_verify import ProjectVerifyResult, verify_project_build_and_clangd
from ui.common import MONO_STYLE, AppContext, BasePage, button_row, group, hint_label, option_checkbox
from ui.pages.cmake_tab import verify_message

PROBE_FROM_BOARD = "按板卡默认（board yaml 的 openocd-probe）"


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
        layout.addWidget(hint_label("RISC-V 芯片不使用 cortex-debug：请在 VS Code 安装 eclipse-cdt.cdt-gdb-vscode。快捷键：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5），按键可在「体感配置与预设」页修改。"))

        # ---------------- 新建工程：板卡方案 → 引脚 → 来源 → 中间件 → 生成 ----------------
        newbox = group("新建 HPM 工程（替代官方 start_gui：选板卡方案与引脚、选来源、勾中间件，一键生成可编译工程）")
        nv = QVBoxLayout(newbox)
        nv.addWidget(
            hint_label(
                "流程：① 在上方「目标板卡」选战队板卡方案（或 SDK 评估板）；② 可用官方引脚插件改引脚后「套用引脚文件」；"
                "③ 选工程来源与中间件；④ 生成。板卡方案会复制进工程的 boards/ 目录，工程提交 Git 后队友直接能编。",
                "HintBlue",
            )
        )

        # ① 板卡方案库
        lib = group("① 板卡方案（默认引脚分配）")
        lg = QGridLayout(lib)
        self.lbl_lib = hint_label("")
        btn_import = QPushButton("导入板卡目录...")
        btn_import.clicked.connect(self._import_board_dialog)
        btn_scan = QPushButton("扫描战队工程...")
        btn_scan.clicked.connect(self._scan_boards)
        btn_from_sdk = QPushButton("以当前评估板新建方案...")
        btn_from_sdk.clicked.connect(self._board_from_sdk)
        btn_lib_dir = QPushButton("打开方案目录")
        btn_lib_dir.clicked.connect(self._open_library_dir)
        lg.addWidget(self.lbl_lib, 0, 0, 1, 3)
        lg.addWidget(button_row(btn_import, btn_scan, btn_from_sdk, btn_lib_dir), 1, 0, 1, 3)
        nv.addWidget(lib)

        # ② 引脚文件
        pin = group("② 引脚分配文件（.hpmpc，先楫官方 HPM Pinmux Tool）")
        pg = QGridLayout(pin)
        self.ed_hpmpc = QLineEdit()
        self.ed_hpmpc.setPlaceholderText("当前板卡方案自带的引脚文件；也可以选自己用插件保存的 .hpmpc")
        btn_hpmpc = QPushButton("选引脚文件...")
        btn_hpmpc.clicked.connect(self._browse_hpmpc)
        self.btn_pin_edit = QPushButton("在 VS Code 引脚插件中编辑")
        self.btn_pin_edit.clicked.connect(self._edit_pins_in_vscode)
        self.btn_pin_preview = QPushButton("预览变更")
        self.btn_pin_preview.clicked.connect(lambda: self._apply_pins(preview_only=True))
        self.btn_pin_apply = QPushButton("套用到板卡方案")
        self.btn_pin_apply.setObjectName("PrimaryBtn")
        self.btn_pin_apply.clicked.connect(lambda: self._apply_pins(preview_only=False))
        pg.addWidget(QLabel("引脚文件："), 0, 0)
        pg.addWidget(self.ed_hpmpc, 0, 1)
        pg.addWidget(btn_hpmpc, 0, 2)
        pg.addWidget(button_row(self.btn_pin_edit, self.btn_pin_preview, self.btn_pin_apply), 1, 1, 1, 2)
        pg.addWidget(
            hint_label(
                "只重新生成 CAN / UART / SPI / I2C / PWM / USB / GPTMR 的 init_xxx_pins()；GPIO、LED、按键等函数原样保留。"
                "原 pinmux.c 里对同一引脚的手改（LOOP_BACK、PAD_CTL、注释掉的片选）会保留。写入前自动备份。"
            ),
            2, 1, 1, 2,
        )
        pg.setColumnStretch(1, 1)
        nv.addWidget(pin)

        # ③ 工程来源
        src = group("③ 工程来源")
        sg = QGridLayout(src)
        self.rb_blank = QRadioButton("空白工程（main.c）")
        self.rb_sample = QRadioButton("SDK 例程")
        self.rb_tpl = QRadioButton("战队工程 / 模板（CMake 或 SES，复制工程 + 战队库）")
        self.rb_blank.setChecked(True)
        self._src_group = QButtonGroup(self)
        for i, rb in enumerate((self.rb_blank, self.rb_sample, self.rb_tpl)):
            self._src_group.addButton(rb, i)
        self._src_group.idToggled.connect(lambda _i, on: on and self._on_source_changed())
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        for rb in (self.rb_blank, self.rb_sample, self.rb_tpl):
            rl.addWidget(rb)
        rl.addStretch()
        sg.addWidget(row, 0, 0, 1, 3)
        self.cb_sample = QComboBox()
        self.cb_sample.setEditable(True)
        self.cb_sample.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_sample.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.cb_sample.completer().setCompletionMode(self.cb_sample.completer().CompletionMode.PopupCompletion)
        self.cb_sample.currentIndexChanged.connect(self._on_sample_changed)
        self.chk_all_samples = QCheckBox("显示不支持的")
        self.chk_all_samples.toggled.connect(lambda _v: self._fill_samples())
        self.lbl_sample = hint_label("")
        self.ed_tpl = QLineEdit()
        self.ed_tpl.setPlaceholderText("战队工程目录：CMake 工程（含 CMakeLists.txt）或老 SES 工程（含 core0.emProject，会自动转换）")
        btn_tpl = QPushButton("选模板...")
        btn_tpl.clicked.connect(self._browse_template)
        self.ed_libs = QLineEdit()
        self.ed_libs.setPlaceholderText("战队库所在仓库（可多个，用 ; 分隔）：模板旁边没有或子模块没拉取时从这里找 robofusionlib 等")
        btn_libs = QPushButton("添加仓库...")
        btn_libs.clicked.connect(self._add_lib_dir)
        self.lbl_tpl = hint_label("")
        self.lbl_sample_title = QLabel("例程：")
        self.lbl_tpl_title = QLabel("模板：")
        self.lbl_libs_title = QLabel("战队库：")
        sg.addWidget(self.lbl_sample_title, 1, 0)
        sg.addWidget(self.cb_sample, 1, 1)
        sg.addWidget(self.chk_all_samples, 1, 2)
        sg.addWidget(self.lbl_sample, 2, 1, 1, 2)
        sg.addWidget(self.lbl_tpl_title, 3, 0)
        sg.addWidget(self.ed_tpl, 3, 1)
        sg.addWidget(btn_tpl, 3, 2)
        sg.addWidget(self.lbl_libs_title, 4, 0)
        sg.addWidget(self.ed_libs, 4, 1)
        sg.addWidget(btn_libs, 4, 2)
        sg.addWidget(self.lbl_tpl, 5, 1, 1, 2)
        sg.setColumnStretch(1, 1)
        self._sample_widgets = (self.lbl_sample_title, self.cb_sample, self.chk_all_samples, self.lbl_sample)
        self._tpl_widgets = (self.lbl_tpl_title, self.ed_tpl, btn_tpl, self.lbl_libs_title, self.ed_libs, btn_libs, self.lbl_tpl)
        nv.addWidget(src)

        # ④ 中间件 + 生成
        gen = group("④ 中间件与生成")
        gg = QGridLayout(gen)
        self.chk_mw: dict[str, QCheckBox] = {}
        mrow = QWidget()
        ml = QHBoxLayout(mrow)
        ml.setContentsMargins(0, 0, 0, 0)
        for key, mw in MIDDLEWARES.items():
            c = QCheckBox(mw.title)
            c.setToolTip(mw.note)
            ml.addWidget(c)
            self.chk_mw[key] = c
        ml.addStretch()
        gg.addWidget(QLabel("中间件："), 0, 0)
        gg.addWidget(mrow, 0, 1, 1, 2)
        gg.addWidget(hint_label("战队模板自己的 CMakeLists 已开启的中间件不会重复添加。hpm_math 只能用软件实现：硬件 DSP 库只支持 Andes 工具链。"), 1, 1, 1, 2)
        self.ed_new_name = QLineEdit()
        self.ed_new_name.setPlaceholderText("工程文件夹名（字母 / 数字 / 下划线 / 短横线）")
        self.ed_new_parent = QLineEdit()
        self.ed_new_parent.setPlaceholderText("新工程放在哪个文件夹下（路径越短越好，hpm_sdk 对长路径敏感）")
        btn_parent = QPushButton("选择位置...")
        btn_parent.clicked.connect(lambda: self._pick_dir(self.ed_new_parent, "选择新工程所在的文件夹"))
        gg.addWidget(QLabel("工程名："), 2, 0)
        gg.addWidget(self.ed_new_name, 2, 1, 1, 2)
        gg.addWidget(QLabel("存放位置："), 3, 0)
        gg.addWidget(self.ed_new_parent, 3, 1)
        gg.addWidget(btn_parent, 3, 2)
        self.btn_new = QPushButton("生成工程并配置 VS Code")
        self.btn_new.setObjectName("PrimaryBtn")
        self.btn_new.clicked.connect(self._create_project)
        gg.addWidget(button_row(self.btn_new), 4, 0, 1, 3)
        gg.setColumnStretch(1, 1)
        nv.addWidget(gen)
        layout.addWidget(newbox)
        self._samples: list[HpmSample] = []
        self._samples_key = ""
        prefs = load_prefs()
        self.ed_tpl.setText(prefs.get("template_dir", ""))
        self.ed_libs.setText(prefs.get("lib_dirs", ""))
        self.ed_new_parent.setText(prefs.get("new_parent", ""))
        for k, on in (prefs.get("middleware") or {}).items():
            if k in self.chk_mw:
                self.chk_mw[k].setChecked(bool(on))
        self._on_source_changed()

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
    def _populate_boards(self, sdk: HpmSdkInstallation | None, select: str = "") -> None:
        prev = self._selected_board()
        prev_name = select or (prev.name if prev else load_prefs().get("board", "hpm6750evk2"))
        self.cb_chip.blockSignals(True)
        self.cb_chip.clear()
        lib = list_library_boards()
        sdk_boards = list_hpm_boards(sdk.hpm_sdk_base) if sdk else []
        boards: list[HpmBoard] = []
        for b in lib:
            self.cb_chip.addItem(f"[方案] {b.name} — {b.soc}" + (f" + {b.on_board_ram.upper()}" if b.on_board_ram else ""), userData=b)
            boards.append(b)
        for b in sdk_boards:
            if b.name in {x.name for x in lib}:
                continue
            self.cb_chip.addItem(f"[SDK 评估板] {b.display_label}", userData=b)
            boards.append(b)
        if not boards:
            self.cb_chip.addItem("先选择 sdk_env（评估板列表来自 hpm_sdk/boards）", userData=None)
        idx = next((i for i, b in enumerate(boards) if b.name == prev_name), 0)
        self.cb_chip.setCurrentIndex(idx)
        self.cb_chip.blockSignals(False)
        self._rules = load_build_type_rules(sdk.root_dir) if sdk else None
        if hasattr(self, "lbl_lib"):
            n53 = sum(1 for b in lib if b.soc.upper().startswith("HPM53"))
            n67 = sum(1 for b in lib if b.soc.upper().startswith("HPM67"))
            self.lbl_lib.setText(
                f"本机板卡方案 {len(lib)} 个（HPM6750 {n67} 个，HPM53xx {n53} 个），保存在 {library_dir()}。"
                + ("" if lib else "\n还没有方案：可「扫描战队工程」导入现有板卡目录，或选中一块评估板后「以当前评估板新建方案」。")
            )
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
            kind = "战队板卡方案" if b.custom else "SDK 评估板（引脚是评估板的）"
            self.lbl_board.setText(f"{kind} | SoC {b.soc} | {ram} | OpenOCD：soc/{b.openocd_soc}.cfg + probes/{b.openocd_probe}.cfg")
        if hasattr(self, "ed_hpmpc"):
            hp = board_hpmpc(b.board_dir) if b is not None and b.custom else None
            self.ed_hpmpc.setText(str(hp) if hp else "")
            for w in (self.btn_pin_preview, self.btn_pin_apply):
                w.setEnabled(b is not None and b.custom)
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
        idx = -1
        for s in self._samples:
            if not s.supported and not show_all:
                continue
            label = s.name if s.supported else f"{s.name}  [不支持：{s.reason}]"
            self.cb_sample.addItem(label, userData=s)
            if s.rel == prev_rel or (not prev_rel and s.rel == "samples/hello_world"):
                idx = self.cb_sample.count() - 1
        self.cb_sample.setCurrentIndex(idx if idx >= 0 else (0 if self.cb_sample.count() else -1))
        self.cb_sample.blockSignals(False)
        self._on_sample_changed(self.cb_sample.currentIndex())

    def _selected_sample(self) -> HpmSample | None:
        d = self.cb_sample.currentData()
        return d if isinstance(d, HpmSample) else None

    def _on_sample_changed(self, _idx: int) -> None:
        s = self._selected_sample()
        if s is None:
            self.lbl_sample.setText("请选择例程（输入关键字可搜索）")
            name = "my_hpm_app"
        else:
            extra = "；双核例程，会连同 core1 一起复制，core0 编译时自动构建 core1" if s.linked_project else ""
            self.lbl_sample.setText(f"来源：hpm_sdk/{s.rel}{extra}" + (f"\n[注意] {s.reason}" if not s.supported else ""))
            name = Path(s.rel).name if Path(s.rel).name not in ("core0", "core1") else Path(s.rel).parent.name
        if self._source() == "sample":
            self._set_auto_name(name)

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
            msg += "\n\n在 VS Code 里：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5），按键可在「体感配置与预设」页修改。首次编译会自动执行 CMake 配置。"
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

    # ------------------------------------------------------------------
    # ① 板卡方案库
    def _reload_boards(self, select: str = "") -> None:
        self._samples_key = ""
        self._populate_boards(self._selected_sdk(), select=select)

    def _require_sdk(self) -> HpmSdkInstallation | None:
        sdk = self._selected_sdk()
        if sdk is None:
            self.warn("提示", "请先在上方选择 sdk_env。")
        return sdk

    def _import_board_dialog(self) -> None:
        sdk = self._require_sdk()
        if sdk is None:
            return
        chosen = QFileDialog.getExistingDirectory(self, "选择板卡目录（含 pinmux.c / board.c / board.h）", self.dialog_dir())
        if chosen:
            self._import_boards([chosen], sdk)

    def _import_boards(self, dirs: list[str], sdk: HpmSdkInstallation) -> None:
        taken = {b.name for b in list_library_boards()} | {b.name for b in list_hpm_boards(sdk.hpm_sdk_base)}
        plan = []
        for d in dirs:
            name = Path(d).name
            if not name.lower().startswith("wpie") or name in taken:
                name = unique_board_name("wpie_" + name if not name.lower().startswith("wpie") else name, taken)
            taken.add(name)
            plan.append((d, name))
        text = "\n".join(f"{n}  ←  {d}" for d, n in plan)
        if not self.ask("导入板卡方案", f"将复制到 {library_dir()}（不改动原目录）：\n\n{text}\n\n继续？"):
            return
        base = sdk.hpm_sdk_base

        def _task(c):
            out = []
            for d, n in plan:
                c.check_cancel()
                try:
                    r = import_board_dir(d, base, name=n)
                    out.append((n, True, r.notes))
                except Exception as exc:  # noqa: BLE001
                    out.append((n, False, [str(exc)]))
            return out

        def _done(results) -> None:
            ok = [n for n, good, _ in results if good]
            lines = []
            for n, good, notes in results:
                lines.append(("✔ " if good else "✘ ") + n)
                lines += [f"    - {x}" for x in notes]
            self._reload_boards(select=ok[0] if ok else "")
            self.log("导入板卡方案：" + ", ".join(ok))
            self.info("导入完成", "\n".join(lines))

        self.run_task("hpm_board_lib", "导入板卡方案", _task, _done)

    def _scan_boards(self) -> None:
        sdk = self._require_sdk()
        if sdk is None:
            return
        chosen = QFileDialog.getExistingDirectory(self, "选择要扫描的战队工程根目录（例如 E:\\W.PIE-project）", self.dialog_dir())
        if not chosen:
            return
        names = {b.name for b in list_hpm_boards(sdk.hpm_sdk_base)}

        def _done(cands) -> None:
            if not cands:
                self.info("扫描结果", "没有找到板卡目录（需要同时含 pinmux.c、board.c、board.h）。")
                return
            lines = []
            for i, c in enumerate(cands, 1):
                tags = [c.soc or "芯片未知", "有 yaml" if c.has_yaml else "无 yaml（会自动补齐）", "有引脚文件" if c.has_hpmpc else "无引脚文件"]
                dup = f"，另有 {len(c.duplicates)} 份相同副本" if c.duplicates else ""
                lines.append(f"{i}. {c.name}（{'，'.join(tags)}{dup}）\n   {c.path}")
            self.log(f"扫描到 {len(cands)} 个不同的板卡目录")
            if self.ask("扫描结果", "找到以下板卡目录（内容相同的副本已合并）：\n\n" + "\n".join(lines) + "\n\n全部导入为板卡方案？"):
                self._import_boards([c.path for c in cands if c.soc], sdk)

        self.run_task("hpm_board_lib", "扫描战队板卡目录", lambda c: find_board_dirs(chosen, sdk_board_names=names), _done)

    def _board_from_sdk(self) -> None:
        sdk, b = self._require_sdk(), self._selected_board()
        if sdk is None or b is None:
            return
        if b.custom:
            self.info("提示", "请先在「目标板卡」里选一块 [SDK 评估板]（例如 hpm5300evk），再以它为底新建方案。")
            return
        taken = {x.name for x in list_library_boards()}
        soc = b.soc.lower()
        name = unique_board_name(f"wpie_{soc}", taken)
        if not self.ask("新建板卡方案", f"以评估板 {b.name} 为底新建方案 {name}：\n\n引脚先和评估板相同，之后用引脚插件改成自己板子的分配，再「套用到板卡方案」。\n\n继续？"):
            return
        base = sdk.hpm_sdk_base

        def _done(res) -> None:
            self._reload_boards(select=res.board.name)
            self.info("已新建板卡方案", f"{res.board.name}（{res.board.soc}）\n\n" + "\n".join(f"- {n}" for n in res.notes))

        self.run_task("hpm_board_lib", "新建板卡方案", lambda c: create_board_from_sdk(base, b.name, name), _done)

    def _open_library_dir(self) -> None:
        d = library_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # ② 引脚文件
    def _browse_hpmpc(self) -> None:
        b = self._selected_board()
        start = self.ed_hpmpc.text().strip() or (b.board_dir if b else "")
        chosen, _ = QFileDialog.getOpenFileName(self, "选择引脚分配文件", self.dialog_dir(start), "HPM Pinmux Tool (*.hpmpc)")
        if chosen:
            self.ed_hpmpc.setText(chosen)

    def _edit_pins_in_vscode(self) -> None:
        """用 VS Code 打开 .hpmpc：装了官方插件会直接进入图形化引脚 / 时钟编辑器，没装就先装。"""
        b = self._selected_board()
        hp = self.ed_hpmpc.text().strip()
        code = self.state.vscode().code_cmd
        if not code or not Path(code).is_file():
            self.warn("未找到 VS Code", "没有检测到 code.cmd。")
            return
        if not hp:
            if b is None or not b.custom:
                self.info("提示", "SDK 评估板没有可编辑的引脚文件。请先「以当前评估板新建方案」，或选一个已有的 .hpmpc。")
                return
            self.info("提示", f"板卡方案 {b.name} 还没有引脚文件。将用 VS Code 打开方案目录：请在引脚插件侧栏新建工程（芯片选 {b.soc}），保存到该目录后回来点「选引脚文件」。")
            self._open_in_vscode(Path(b.board_dir))
            return
        installed = self._pinmux_ext_installed(code)
        if not installed:
            if not self.ask("安装引脚插件", f"需要先在 VS Code 安装先楫官方插件 {PINMUX_EXTENSION_ID}（HPM Pinmux Tool）。现在安装？"):
                return

        def _task(c):
            from core.extensions import install_extensions

            if not installed:
                res = install_extensions(code, [PINMUX_EXTENSION_ID], log_cb=c.log, cancel=c.cancel)
                ok, msg = res.get(PINMUX_EXTENSION_ID, (False, "未知错误"))
                if not ok:
                    raise RuntimeError(f"插件安装失败：{msg}")
            return True

        def _done(_r) -> None:
            folder = Path(hp).parent
            cmd = ["cmd.exe", "/c", code, str(folder), str(hp)] if code.lower().endswith(".cmd") else [code, str(folder), str(hp)]
            subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, close_fds=True, env=os.environ.copy())
            self.log(f"已用 VS Code 打开引脚文件：{hp}")
            self.info(
                "在 VS Code 中编辑引脚",
                "插件打开后在图形界面里改引脚并保存（Ctrl+S）。\n\n改完回到这里点「预览变更」确认，再「套用到板卡方案」。"
                "\n\n注意：插件自己的「生成代码」只输出一个整体的 init_pins()，不要用它覆盖板卡目录里的 pinmux.c。",
            )

        self.run_task("vscode_ext", "准备 HPM 引脚插件", _task, _done, [self.btn_pin_edit])

    def _pinmux_ext_installed(self, code: str) -> bool:
        ext_dir = self.state.vscode().extensions_dir
        if ext_dir and Path(ext_dir).is_dir():
            return any(p.name.lower().startswith(PINMUX_EXTENSION_ID.lower() + "-") for p in Path(ext_dir).iterdir())
        return False

    def _apply_pins(self, preview_only: bool) -> None:
        sdk, b = self._require_sdk(), self._selected_board()
        if sdk is None or b is None:
            return
        if not b.custom:
            self.info("提示", "引脚文件只能套用到战队板卡方案上（SDK 评估板目录不修改）。")
            return
        hp = self.ed_hpmpc.text().strip()
        if not hp or not Path(hp).is_file():
            self.warn("提示", "请先选择引脚文件（.hpmpc）。")
            return
        base = sdk.hpm_sdk_base
        mgr = self.backup_mgr

        def _done(res) -> None:
            if preview_only:
                self._show_text("引脚变更预览", f"{b.name} ← {Path(hp).name}\n\n{res.summary}\n\n---------- 生成的 pinmux.c ----------\n{res.pinmux_c}")
                return
            self.files_changed()
            self.log(f"已套用引脚文件 {Path(hp).name} 到板卡方案 {b.name}")
            self.info("套用完成", f"已更新 {b.name}/pinmux.c、pinmux.h（写入前已备份）。\n\n{res.summary}\n\n之后新建的工程会使用新引脚；已有工程需要重新复制 boards/{b.name}/。")

        def _err(exc: BaseException, _t: str) -> None:
            self.warn("无法套用引脚文件", str(exc))

        if preview_only:
            self.run_task("hpm_pins", "预览引脚变更", lambda c: preview_apply_hpmpc(b, hp, base), _done, [self.btn_pin_preview], _err)
            return
        if not self.ask("套用引脚文件", f"用 {Path(hp).name} 重新生成板卡方案 {b.name} 的 pinmux.c / pinmux.h（写入前自动备份）。建议先点「预览变更」。继续？"):
            return
        self.run_task("hpm_pins", "套用引脚文件", lambda c: apply_hpmpc(b, hp, base, backup_mgr=mgr), _done, [self.btn_pin_apply], _err)

    def _show_text(self, title: str, text: str) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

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

    # ------------------------------------------------------------------
    # ③ 来源
    def _source(self) -> str:
        return {0: "blank", 1: "sample", 2: "template"}.get(self._src_group.checkedId(), "blank")

    def _on_source_changed(self) -> None:
        s = self._source()
        for w in self._sample_widgets:
            w.setVisible(s == "sample")
        for w in self._tpl_widgets:
            w.setVisible(s == "template")
        if s == "template":
            self._check_template()
        elif s == "sample":
            self._on_sample_changed(self.cb_sample.currentIndex())
        else:
            self._set_auto_name("my_hpm_app")

    def _browse_template(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择战队模板工程目录（含 CMakeLists.txt）", self.dialog_dir(self.ed_tpl.text().strip()))
        if chosen:
            self.ed_tpl.setText(chosen)
            self._check_template()

    def _add_lib_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择包含 robofusionlib 等战队库的仓库目录", self.dialog_dir())
        if chosen:
            cur = [x for x in self.ed_libs.text().split(";") if x.strip()]
            if chosen not in cur:
                cur.append(chosen)
            self.ed_libs.setText(";".join(cur))
            self._check_template()

    def _lib_dirs(self) -> list[str]:
        return [x.strip() for x in self.ed_libs.text().split(";") if x.strip()]

    def _check_template(self) -> None:
        tpl = self.ed_tpl.text().strip()
        self.lbl_tpl.setStyleSheet("")
        if not tpl:
            self.lbl_tpl.setText("选择一个战队工程：CMake 工程直接复制；老 SES 工程（.emProject）会转换成 CMake 工程。")
            return
        sdk = self._selected_sdk()
        try:
            emp = find_ses_main_project(tpl)
            if emp is not None:
                if sdk is None:
                    raise ValueError("请先选择 sdk_env")
                from core.hpm_ses_convert import plan_ses_project

                plan = plan_ses_project(emp, sdk.hpm_sdk_base)
                self.lbl_tpl.setText(f"SES 工程 {emp.name}，将转换为 CMake 工程：\n" + plan.summary)
                self.lbl_tpl.setStyleSheet("color: #9A6700;" if plan.warnings else "")
                self._set_auto_name(Path(tpl).parent.name if Path(tpl).is_dir() else Path(tpl).parent.parent.name)
                return
            plan = plan_team_template(tpl, self._lib_dirs())
        except Exception as exc:  # noqa: BLE001
            self.lbl_tpl.setText(f"[不可用] {exc}")
            self.lbl_tpl.setStyleSheet("color: #CF222E;")
            return
        lines = [f"✔ ../{k} ← {v}" for k, v in plan.sibling_sources.items()]
        lines += [f"✘ ../{k} 找不到或不完整（{', '.join(v[:2])}）" for k, v in plan.missing.items()]
        lines += [f"! {w}" for w in plan.warnings]
        self.lbl_tpl.setText("\n".join(lines) or "模板没有引用 ../ 下的战队库")
        self.lbl_tpl.setStyleSheet("color: #CF222E;" if plan.missing else ("color: #9A6700;" if plan.warnings else ""))
        self._set_auto_name(Path(tpl).parent.name if Path(tpl).parent.name else Path(tpl).name)

    def _set_auto_name(self, name: str) -> None:
        name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name).strip("_") or "my_hpm_app"
        cur = self.ed_new_name.text().strip()
        if not cur or cur == getattr(self, "_auto_name", ""):
            self.ed_new_name.setText(name)
        self._auto_name = name

    # ------------------------------------------------------------------
    # ④ 生成
    def _create_project(self) -> None:
        sdk, board = self._selected_sdk(), self._selected_board()
        if sdk is None or board is None:
            self.warn("提示", "请先在上方选择 sdk_env 和目标板卡。")
            return
        source = self._source()
        sample = self._selected_sample() if source == "sample" else None
        if source == "sample" and sample is None:
            self.info("提示", "请选择一个 SDK 例程（列表还在读取时请稍候）。")
            return
        tpl = self.ed_tpl.text().strip() if source == "template" else ""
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
        is_ses = source == "template" and find_ses_main_project(tpl) is not None
        if source == "template" and not is_ses:
            try:
                plan = plan_team_template(tpl, self._lib_dirs())
            except Exception as exc:  # noqa: BLE001
                self.warn("模板不可用", str(exc))
                return
            if plan.missing:
                self.warn("缺少战队库", "以下库找不到或不完整，请在「战队库」里添加包含它们的仓库：\n" + "\n".join(f"../{k}" for k in plan.missing))
                return
        if not board.custom and not self.ask(
            "使用的是 SDK 评估板", f"当前目标板卡是 SDK 评估板 {board.name}，引脚是评估板的，不是战队板子的。\n\n仍然继续？", danger=True
        ):
            return
        if sample is not None and not sample.supported:
            if not self.ask("例程可能不支持该板卡", f"{sample.name}：{sample.reason}\n\n仍然创建？", danger=True):
                return
        rules = getattr(self, "_rules", None)
        build_type = self.cb_build.currentData() or "flash_xip"
        if rules is not None:
            avail = available_build_types(board, rules, sdk.hpm_sdk_base, sample.excluded_targets if sample else [])
            if build_type not in avail:
                build_type = default_build_type(board, rules, avail)
        mw = [k for k, c in self.chk_mw.items() if c.isChecked()]
        src_txt = {"blank": "空白工程", "sample": f"例程 {sample.name if sample else ''}", "template": f"{'SES 工程（转换为 CMake）' if is_ses else '战队模板'} {tpl}"}[source]
        bt_txt = "按 SES 工程的链接脚本" if is_ses else build_type
        mw_txt = "、".join(MIDDLEWARES[k].title for k in mw) or "无"
        if not self.ask(
            "确认生成工程",
            f"位置：{dest}\n板卡：{board.name}（{board.soc}）\n来源：{src_txt}\n中间件：{mw_txt}\n编译类型：{bt_txt}\n\n继续？",
        ):
            return
        save_prefs(
            board=board.name,
            template_dir=self.ed_tpl.text().strip(),
            lib_dirs=self.ed_libs.text().strip(),
            new_parent=parent,
            middleware={k: c.isChecked() for k, c in self.chk_mw.items()},
        )
        probe = self._probe_label()
        portable = self.chk_portable.isChecked()
        mgr = self.backup_mgr
        libs = self._lib_dirs()

        def _task(c):
            res = create_project(sdk.hpm_sdk_base, board, parent, name, source=source, sample=sample, template_dir=tpl or None, lib_dirs=libs, middleware=mw)
            c.check_cancel()
            bt = res.build_type or build_type
            files = generate_hpm_vscode_project_config(
                res.project_dir, sdk, res.board, probe, portable_mode=portable, backup_mgr=mgr, build_type=bt, secondary_core_dir=res.secondary_core_dir
            )
            return res, files

        def _done(payload) -> None:
            res, files = payload
            self.files_changed()
            self.ed_proj.setText(str(res.project_dir))
            self._refresh_build_types()
            self.log(f"已新建 HPM 工程：{res.project_dir}（BOARD={files['board']}，HPM_BUILD_TYPE={files['build_type']}）")
            notes = "\n".join(f"- {n}" for n in res.notes)
            if self.ask(
                "生成完成",
                f"工程：{res.project_dir}\n\n{notes}\n\n用 VS Code 打开后：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5），按键可在「体感配置与预设」页修改。首次编译会自动执行 CMake 配置。\n\n现在用 VS Code 打开吗？",
            ):
                self._open_in_vscode(res.project_dir)

        def _err(exc: BaseException, _t: str) -> None:
            self.warn("生成失败", str(exc))

        self.run_task("project_write", "新建 HPM 工程", _task, _done, [self.btn_new], _err)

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
