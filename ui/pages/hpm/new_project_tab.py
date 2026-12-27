"""HPM 子页「新建 / 复刻工程」：选板卡 → 改引脚 → 选空白或例程、中间件、战队库 → 生成可直接编译的 CMake 工程。

复刻模式只需要选一个战队工程文件夹（SES 或 CMake），板卡、下载器、编译类型和战队库都自动识别。
板卡方案库（导入 / 扫描 / 新建 / 删除）与引脚表也在这里。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.extensions import install_extensions
from core.hpm.board import (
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
from core.hpm.board_lib import (
    PINMUX_EXTENSION_ID,
    board_hpmpc,
    create_board_from_sdk,
    delete_library_board,
    find_board_dirs,
    find_library_board_by_source,
    import_board_dir,
    library_dir,
    list_library_boards,
    load_prefs,
    looks_like_eval_copy,
    read_board_note,
    save_prefs,
    unique_board_name,
)
from core.hpm.localize import localize_project
from core.hpm.pinmux import parse_hpmpc
from core.hpm.pintable import apply_pin_table, load_pin_table, preview_pin_table, save_as_new_board, split_signal
from core.hpm.project import MIDDLEWARES, create_project, find_project_board, plan_team_template, template_needed_libs
from core.hpm.sdk import HpmSdkInstallation
from core.hpm.ses import find_ses_main_project
from core.hpm.ses_convert import plan_ses_project
from core.hpm.teamlib import discover_lib_dirs, plan_team_libs
from core.hpm.workspace import configure_for_clangd, generate_hpm_vscode_project_config
from core.proc import CREATE_NO_WINDOW
from ui.common import AppContext, button_row, group, hint_label, option_checkbox
from ui.pages.hpm.common import HpmTabBase, probe_combo, probe_label
from ui.pages.hpm.pin_widget import PinTableWidget


class HpmNewProjectTab(HpmTabBase):
    project_created = Signal(str)  # 生成成功后发出工程目录（「已有工程」子页据此预填）

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        self._rules = None
        newbox = group("新建工程")
        nv = QVBoxLayout(newbox)
        mrow = QWidget()
        ml = QHBoxLayout(mrow)
        ml.setContentsMargins(0, 0, 0, 0)
        # 模式用两个可选中的大按钮（单选圆点在部分高分屏上看不清）
        self.rb_mode_new = QPushButton("① 新建工程（选板卡 → 改引脚 → 生成）")
        self.rb_mode_copy = QPushButton("② 复刻现有战队工程（SES 或 CMake）")
        for b_ in (self.rb_mode_new, self.rb_mode_copy):
            b_.setObjectName("ModeBtn")
            b_.setCheckable(True)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.rb_mode_new, 0)
        self._mode_group.addButton(self.rb_mode_copy, 1)
        ml.addWidget(self.rb_mode_new)
        ml.addWidget(self.rb_mode_copy)
        ml.addStretch()
        nv.addWidget(mrow)

        # 新建：板卡 + 引脚表 + 来源 + 中间件
        self.new_panel = QWidget()
        np_ = QVBoxLayout(self.new_panel)
        np_.setContentsMargins(0, 0, 0, 0)
        brow = QGridLayout()
        self.cb_chip = QComboBox()  # 板卡方案 + SDK 评估板
        self.cb_chip.currentIndexChanged.connect(self._on_board_changed)
        btn_mgr = QPushButton("管理板卡方案...")
        btn_mgr.clicked.connect(self._open_board_manager)
        self.lbl_board = hint_label("")
        self.lbl_lib = hint_label("")
        brow.addWidget(QLabel("板卡："), 0, 0)
        brow.addWidget(self.cb_chip, 0, 1)
        brow.addWidget(btn_mgr, 0, 2)
        brow.addWidget(self.lbl_board, 1, 1, 1, 2)
        brow.addWidget(self.lbl_lib, 2, 1, 1, 2)
        brow.setColumnStretch(1, 1)
        np_.addLayout(brow)
        pin_box = group("引脚分配（只列出这颗芯片能接的引脚；默认是板卡方案现有的分配）")
        pv = QVBoxLayout(pin_box)
        self.pin_table = PinTableWidget()
        pv.addWidget(self.pin_table)
        self.btn_pin_preview = QPushButton("预览 pinmux.c")
        self.btn_pin_preview.clicked.connect(self._preview_pins)
        self.btn_pin_save = QPushButton("保存到板卡方案")
        self.btn_pin_save.clicked.connect(self._save_pins_to_board)
        self.btn_pin_saveas = QPushButton("另存为新板卡方案...")
        self.btn_pin_saveas.clicked.connect(self._save_pins_as_board)
        btn_pin_load = QPushButton("从 .hpmpc 载入...")
        btn_pin_load.clicked.connect(self._load_pins_from_hpmpc)
        self.btn_pin_edit = QPushButton("高级：官方引脚插件...")
        self.btn_pin_edit.setToolTip("先楫官方 HPM Pinmux Tool：可配置封装、上下拉、驱动强度与时钟")
        self.btn_pin_edit.clicked.connect(self._edit_pins_in_vscode)
        pv.addWidget(button_row(self.btn_pin_preview, self.btn_pin_save, self.btn_pin_saveas, btn_pin_load, self.btn_pin_edit))
        pv.addWidget(
            hint_label(
                "改动只写进新工程自己的 boards/ 目录；想让以后的工程也用这套引脚，点「保存到板卡方案」或「另存为新板卡方案」。"
                "只生成 CAN / UART / SPI / I2C / PWM / USB / 定时器的引脚初始化；GPIO、LED、按键与上下拉沿用原代码。"
                "SDK 里没有封装信息，选了封装上没引出的引脚不会报错。"
            )
        )
        np_.addWidget(pin_box)
        srow = QGridLayout()
        self.rb_blank = QRadioButton("空白工程（main.c）")
        self.rb_sample = QRadioButton("SDK 例程：")
        self.rb_blank.setChecked(True)
        self._src_group = QButtonGroup(self)
        self._src_group.addButton(self.rb_blank, 0)
        self._src_group.addButton(self.rb_sample, 1)
        self._src_group.idToggled.connect(lambda _i, on: on and self._on_source_changed())
        self.cb_sample = QComboBox()
        self.cb_sample.setEditable(True)
        self.cb_sample.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cb_sample.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.cb_sample.completer().setCompletionMode(self.cb_sample.completer().CompletionMode.PopupCompletion)
        self.cb_sample.currentIndexChanged.connect(self._on_sample_changed)
        self.chk_all_samples = QCheckBox("显示不支持的")
        self.chk_all_samples.toggled.connect(lambda _v: self._fill_samples())
        self.lbl_sample = hint_label("")
        srow.addWidget(QLabel("来源："), 0, 0)
        srow.addWidget(self.rb_blank, 0, 1)
        srow.addWidget(self.rb_sample, 1, 1)
        srow.addWidget(self.cb_sample, 1, 2)
        srow.addWidget(self.chk_all_samples, 1, 3)
        srow.addWidget(self.lbl_sample, 2, 2, 1, 2)
        self.chk_mw: dict[str, QCheckBox] = {}
        mwrow = QWidget()
        mwl = QHBoxLayout(mwrow)
        mwl.setContentsMargins(0, 0, 0, 0)
        for key, mw in MIDDLEWARES.items():
            c = QCheckBox(mw.title)
            c.setToolTip(mw.note)
            mwl.addWidget(c)
            self.chk_mw[key] = c
        mwl.addStretch()
        srow.addWidget(QLabel("中间件："), 3, 0)
        srow.addWidget(mwrow, 3, 1, 1, 3)
        self.chk_teamlib = QCheckBox("附带战队库（robofusionlib、裁判系统、遥控，作为 git 子模块）")
        self.chk_teamlib.setToolTip("按参考工程实际编译的文件加入，配置头文件（rfl_config.h 等）一并复制；以后可以 git submodule update --remote 拉取更新")
        self.chk_teamlib.toggled.connect(lambda _v: self._check_teamlib())
        self.ed_teamlib_ref = QLineEdit()
        self.ed_teamlib_ref.setPlaceholderText("参考工程：用哪个战队工程的库文件列表与配置（默认取板卡方案的来源工程）")
        self.ed_teamlib_ref.editingFinished.connect(self._check_teamlib)
        self.btn_teamlib_ref = QPushButton("选参考工程...")
        self.btn_teamlib_ref.clicked.connect(self._browse_teamlib_ref)
        self.lbl_teamlib = hint_label("")
        srow.addWidget(QLabel("战队库："), 4, 0)
        srow.addWidget(self.chk_teamlib, 4, 1, 1, 3)
        srow.addWidget(self.ed_teamlib_ref, 5, 1, 1, 2)
        srow.addWidget(self.btn_teamlib_ref, 5, 3)
        srow.addWidget(self.lbl_teamlib, 6, 1, 1, 3)
        srow.setColumnStretch(2, 1)
        np_.addLayout(srow)
        nv.addWidget(self.new_panel)

        # 复刻：只选工程目录，其余自动识别
        self.copy_panel = QWidget()
        cp = QGridLayout(self.copy_panel)
        cp.setContentsMargins(0, 0, 0, 0)
        self.ed_tpl = QLineEdit()
        self.ed_tpl.setPlaceholderText("选择战队工程目录：SES 工程（含 core0.emProject，会转换成 CMake）或 CMake 工程")
        self.ed_tpl.editingFinished.connect(self._check_template)
        btn_tpl = QPushButton("选择工程...")
        btn_tpl.clicked.connect(self._browse_template)
        self.lbl_tpl = hint_label("")
        cp.addWidget(QLabel("工程："), 0, 0)
        cp.addWidget(self.ed_tpl, 0, 1)
        cp.addWidget(btn_tpl, 0, 2)
        cp.addWidget(self.lbl_tpl, 1, 1, 1, 2)
        cp.setColumnStretch(1, 1)
        nv.addWidget(self.copy_panel)

        grow = QGridLayout()
        self.ed_new_name = QLineEdit()
        self.ed_new_name.setPlaceholderText("工程文件夹名（字母 / 数字 / 下划线 / 短横线）")
        self.ed_new_parent = QLineEdit()
        self.ed_new_parent.setPlaceholderText("新工程放在哪个文件夹下（路径越短越好，hpm_sdk 对长路径敏感）")
        btn_parent = QPushButton("选择位置...")
        btn_parent.clicked.connect(lambda: self._pick_dir(self.ed_new_parent, "选择新工程所在的文件夹"))
        self.chk_open_after = QCheckBox("生成后用 VS Code 打开")
        self.chk_open_after.setChecked(True)
        self.chk_localize = QCheckBox("把 SDK 库复制进工程")
        self.chk_localize.setToolTip(
            "用官方 localize_sdk.py 把工程用到的 hpm_sdk 文件（约 10 MB）复制进工程，CMakeLists 改为使用这份副本：\n"
            "拷到没装同版本 SDK 的电脑也能编译，SDK 升级也不影响这个工程。以后要加中间件需要先还原再重新复制。双核工程不支持。"
        )
        grow.addWidget(QLabel("工程名："), 0, 0)
        grow.addWidget(self.ed_new_name, 0, 1, 1, 2)
        grow.addWidget(QLabel("存放位置："), 1, 0)
        grow.addWidget(self.ed_new_parent, 1, 1)
        grow.addWidget(btn_parent, 1, 2)
        grow.setColumnStretch(1, 1)
        nv.addLayout(grow)
        self.btn_new = QPushButton("生成工程")
        self.btn_new.setObjectName("PrimaryBtn")
        self.btn_new.clicked.connect(self._create_project)
        nv.addWidget(button_row(self.btn_new, self.chk_open_after, self.chk_localize))
        layout.addWidget(newbox)

        # ---------------- 高级选项（默认收起） ----------------
        self.btn_adv = QToolButton()
        self.btn_adv.setText("高级选项（编译类型、下载器、多板总仓、团队共享、战队库目录）")
        self.btn_adv.setCheckable(True)
        self.btn_adv.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_adv.setArrowType(Qt.ArrowType.RightArrow)
        layout.addWidget(self.btn_adv)
        self.adv_panel = QWidget()
        ag = QGridLayout(self.adv_panel)
        ag.setContentsMargins(18, 0, 0, 0)
        self.cb_build = QComboBox()
        self.cb_probe = probe_combo()
        self.ed_mono = QLineEdit()
        self.ed_mono.setPlaceholderText("可选：多板总仓根目录（合并写入总仓 .vscode/）")
        btn_mono = QPushButton("选总仓...")
        btn_mono.clicked.connect(lambda: self._pick_dir(self.ed_mono, "选择多板 Monorepo 总仓根目录"))
        self.ed_elf = QLineEdit("build/output/demo.elf")
        self.ed_libs = QLineEdit()
        self.ed_libs.setPlaceholderText("可选：额外的战队库仓库（用 ; 分隔）。不填时自动在工程附近查找 robofusionlib 等")
        btn_libs = QPushButton("添加仓库...")
        btn_libs.clicked.connect(self._add_lib_dir)
        box_p, self.chk_portable = option_checkbox(
            "团队可共享模式（零盘符硬编码）",
            "仓库内只写 ${config:embedded.*} 占位符；每位成员在「VS Code 设置」页把 HPM 路径写入自己的全局 settings.json",
            False,
        )
        ag.addWidget(QLabel("编译类型："), 0, 0)
        ag.addWidget(self.cb_build, 0, 1, 1, 2)
        ag.addWidget(QLabel("调试下载器："), 1, 0)
        ag.addWidget(self.cb_probe, 1, 1, 1, 2)
        ag.addWidget(QLabel("总仓根目录："), 2, 0)
        ag.addWidget(self.ed_mono, 2, 1)
        ag.addWidget(btn_mono, 2, 2)
        ag.addWidget(QLabel("战队库目录："), 3, 0)
        ag.addWidget(self.ed_libs, 3, 1)
        ag.addWidget(btn_libs, 3, 2)
        ag.addWidget(QLabel("ELF 相对路径："), 4, 0)
        ag.addWidget(self.ed_elf, 4, 1, 1, 2)
        ag.addWidget(box_p, 5, 0, 1, 3)
        ag.setColumnStretch(1, 1)
        self.adv_panel.setVisible(False)
        self.btn_adv.toggled.connect(self._toggle_advanced)
        layout.addWidget(self.adv_panel)

        self._samples: list[HpmSample] = []
        self._samples_key = ""
        self._copy_info: dict = {}
        prefs = load_prefs()
        self.ed_tpl.setText(prefs.get("template_dir", ""))
        self.ed_libs.setText(prefs.get("lib_dirs", ""))
        self.ed_new_parent.setText(prefs.get("new_parent", ""))
        for k, on in (prefs.get("middleware") or {}).items():
            if k in self.chk_mw:
                self.chk_mw[k].setChecked(bool(on))
        self.chk_localize.setChecked(bool(prefs.get("localize", False)))
        self._teamlib_plan = None
        self._teamlib_key = ""
        self.ed_teamlib_ref.setText(prefs.get("teamlib_ref", ""))
        self.chk_teamlib.blockSignals(True)
        self.chk_teamlib.setChecked(bool(prefs.get("teamlib", False)))
        self.chk_teamlib.blockSignals(False)
        (self.rb_mode_copy if prefs.get("mode") == "copy" else self.rb_mode_new).setChecked(True)
        self._mode_group.idToggled.connect(lambda _i, on: on and self._on_mode_changed())
        self._on_mode_changed()
        layout.addStretch()
        self.state.hpm_sdk_selected.connect(self._on_sdk_changed)
        self._on_sdk_changed()

    def _on_sdk_changed(self) -> None:
        self._samples_key = ""
        self._populate_boards(self._selected_sdk())

    def _populate_boards(self, sdk: HpmSdkInstallation | None, select: str = "") -> None:
        prev = self._selected_board()
        prev_name = select or (prev.name if prev else load_prefs().get("board", ""))
        self.cb_chip.blockSignals(True)
        self.cb_chip.clear()
        lib = list_library_boards()
        sdk_boards = list_hpm_boards(sdk.hpm_sdk_base) if sdk else []
        boards: list[HpmBoard] = []
        evk_copies = {b.name for b in lib if looks_like_eval_copy(b.board_dir)}
        for b in lib:
            tag = "[方案·评估板副本]" if b.name in evk_copies else "[方案]"
            self.cb_chip.addItem(f"{tag} {b.name} — {b.soc}" + (f" + {b.on_board_ram.upper()}" if b.on_board_ram else ""), userData=b)
            boards.append(b)
        for b in sdk_boards:
            if b.name in {x.name for x in lib}:
                continue
            self.cb_chip.addItem(f"[SDK 评估板] {b.display_label}", userData=b)
            boards.append(b)
        if not boards:
            self.cb_chip.addItem("先选择 sdk_env（评估板列表来自 hpm_sdk/boards）", userData=None)
        # 默认：上次实际用过的板卡 → 战队板卡方案（不含评估板副本）→ 第一项
        idx = next((i for i, b in enumerate(boards) if b.name == prev_name), -1)
        if idx < 0:
            idx = next((i for i, b in enumerate(boards) if b.custom and b.name not in evk_copies), 0)
        self.cb_chip.setCurrentIndex(idx)
        self.cb_chip.blockSignals(False)
        self._rules = load_build_type_rules(sdk.root_dir) if sdk else None
        if hasattr(self, "lbl_lib"):
            n53 = sum(1 for b in lib if b.soc.upper().startswith("HPM53"))
            n67 = sum(1 for b in lib if b.soc.upper().startswith("HPM67"))
            self.lbl_lib.setText(
                f"本机板卡方案 {len(lib)} 个（HPM6750 {n67} 个，HPM53xx {n53} 个）。"
                + ("" if lib else "还没有方案：点「管理板卡方案...」从战队工程导入，或选一块评估板直接改引脚。")
                + (f"\n! {'、'.join(sorted(evk_copies))} 是 SDK 评估板的原样副本（战队工程里没有编译它），可在「管理板卡方案...」里删除。" if evk_copies else "")
            )
        self._on_board_changed(idx)

    def _selected_board(self) -> HpmBoard | None:
        d = self.cb_chip.currentData() if self.cb_chip.count() else None
        return d if isinstance(d, HpmBoard) else None

    def _reload_boards(self, select: str = "") -> None:
        self._samples_key = ""
        self._populate_boards(self._selected_sdk(), select=select)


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

    def _open_board_manager(self) -> None:
        """板卡方案管理：从战队工程导入 / 扫描 / 以评估板新建 / 打开方案目录（平时不用打开）。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("管理板卡方案")
        dlg.resize(620, 260)
        lay = QVBoxLayout(dlg)
        lib = list_library_boards()
        lay.addWidget(hint_label(f"板卡方案保存在 {library_dir()}，共 {len(lib)} 个：" + ("、".join(b.name for b in lib) or "（空）")))
        lay.addWidget(hint_label("复刻战队工程时会自动导入工程自带的板卡，一般不需要在这里手动导入。"))
        copies = [b for b in lib if looks_like_eval_copy(b.board_dir)]
        if copies:
            lay.addWidget(hint_label(
                "以下方案是 SDK 评估板的原样副本（以前扫描 SES 工程 sdk_support/boards/ 时一起导入的，战队工程并没有编译它）：" + "、".join(b.name for b in copies),
                "HintWarn",
            ))
            bdel = QPushButton(f"删除评估板副本（{len(copies)} 个）")
            bdel.setObjectName("DangerBtn")
            bdel.clicked.connect(lambda _c=False: (dlg.accept(), self._delete_eval_copies(copies)))
            lay.addWidget(bdel)
        btns = [
            ("扫描战队工程...", self._scan_boards, "在一个目录树里找出所有板卡目录，一次导入"),
            ("导入板卡目录...", self._import_board_dialog, "导入单个含 pinmux.c / board.c / board.h 的目录"),
            ("以当前评估板新建方案", self._board_from_sdk, "先在「板卡」下拉框选一块 SDK 评估板"),
            ("打开方案目录", self._open_library_dir, ""),
        ]
        for text, fn, tip in btns:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, f=fn: (dlg.accept(), f()))
            lay.addWidget(b)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.exec()

    def _delete_eval_copies(self, boards: list[HpmBoard]) -> None:
        names = "\n".join(f"- {b.name}（{b.board_dir}）" for b in boards)
        if not self.ask("删除板卡方案", f"将从板卡方案库删除：\n{names}\n\n已经生成的工程不受影响（工程里有自己的 boards/ 副本）。继续？", danger=True):
            return
        for b in boards:
            delete_library_board(b.name)
        self.log("已删除评估板副本方案：" + ", ".join(b.name for b in boards))
        self._reload_boards()

    def _open_library_dir(self) -> None:
        d = library_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))  # type: ignore[attr-defined]

    def _load_pin_table(self) -> None:
        sdk, b = self._selected_sdk(), self._selected_board()
        if not hasattr(self, "pin_table"):
            return
        if sdk is None or b is None:
            self.pin_table.set_table(None)
            return
        try:
            self.pin_table.set_table(load_pin_table(b.board_dir, sdk.hpm_sdk_base, b.soc))
        except Exception as exc:  # noqa: BLE001
            self.pin_table.set_table(None)
            self.log(f"[WARN] 读取 {b.name} 的引脚失败：{exc}")
        for w in (self.btn_pin_save,):
            w.setEnabled(b.custom)
        self.btn_pin_save.setToolTip("" if b.custom else "SDK 评估板目录不修改；请用「另存为新板卡方案」")

    def _pin_errors(self) -> list[str]:
        return [f"{x.inst}.{x.signal}：{x.text}" for x in self.pin_table.issues() if x.level == "error"]

    def _preview_pins(self) -> None:
        sdk, t = self._selected_sdk(), self.pin_table.table()
        if sdk is None or t is None:
            return
        try:
            res = preview_pin_table(t, self.pin_table.selection(), sdk.hpm_sdk_base)
        except Exception as exc:  # noqa: BLE001
            self.warn("无法生成", str(exc))
            return
        self._show_text("pinmux.c 预览", f"{res.summary}\n\n---------- pinmux.c ----------\n{res.pinmux_c}\n\n---------- pinmux.h ----------\n{res.pinmux_h}")

    def _save_pins_to_board(self) -> None:
        sdk, b, t = self._selected_sdk(), self._selected_board(), self.pin_table.table()
        if sdk is None or b is None or t is None or not b.custom:
            return
        if not self.pin_table.is_modified():
            self.info("提示", "引脚与板卡方案一致，没有需要保存的修改。")
            return
        if self._pin_errors():
            self.warn("引脚有冲突", "\n".join(self._pin_errors()))
            return
        if not self.ask("保存到板卡方案", f"用当前引脚表重新生成板卡方案 {b.name} 的 pinmux.c / pinmux.h（写入前自动备份）。以后新建的工程都会用这套引脚。继续？"):
            return
        try:
            res = apply_pin_table(t, self.pin_table.selection(), sdk.hpm_sdk_base, backup_mgr=self.backup_mgr)
        except Exception as exc:  # noqa: BLE001
            self.warn("保存失败", str(exc))
            return
        self.files_changed()
        self.log(f"已更新板卡方案 {b.name} 的引脚")
        self._load_pin_table()
        self.info("已保存", f"{b.name}\n\n{res.summary}")

    def _save_pins_as_board(self) -> None:
        sdk, b, t = self._selected_sdk(), self._selected_board(), self.pin_table.table()
        if sdk is None or b is None or t is None:
            return
        if self._pin_errors():
            self.warn("引脚有冲突", "\n".join(self._pin_errors()))
            return
        taken = {x.name for x in list_library_boards()} | {x.name for x in list_hpm_boards(sdk.hpm_sdk_base)}
        name, ok = QInputDialog.getText(self, "另存为新板卡方案", "新方案名（字母、数字、下划线）：", text=unique_board_name(f"wpie_{b.soc.lower()}", taken))
        if not ok or not name.strip():
            return
        try:
            if b.custom:
                dest = save_as_new_board(b, name.strip(), t, self.pin_table.selection(), sdk.hpm_sdk_base, library_dir())
            else:
                res = create_board_from_sdk(sdk.hpm_sdk_base, b.name, name.strip())
                nb = res.board
                t2 = load_pin_table(nb.board_dir, sdk.hpm_sdk_base, nb.soc)
                apply_pin_table(t2, self.pin_table.selection(), sdk.hpm_sdk_base)
                dest = Path(nb.board_dir)
        except Exception as exc:  # noqa: BLE001
            self.warn("另存失败", str(exc))
            return
        self.files_changed()
        self.log(f"已新建板卡方案 {dest.name}")
        self._reload_boards(select=dest.name)
        self.info("已另存", f"新板卡方案：{dest.name}\n位置：{dest}")

    def _load_pins_from_hpmpc(self) -> None:
        b, t = self._selected_board(), self.pin_table.table()
        if b is None or t is None:
            return
        chosen, _ = QFileDialog.getOpenFileName(self, "选择引脚文件", self.dialog_dir(b.board_dir), "HPM Pinmux Tool (*.hpmpc)")
        if not chosen:
            return
        try:
            hp = parse_hpmpc(chosen)
        except ValueError as exc:
            self.warn("无法读取", str(exc))
            return
        if hp.soc and hp.soc != b.soc.upper():
            self.warn("芯片不一致", f"引脚文件的芯片是 {hp.soc}，当前板卡是 {b.soc}。")
            return
        sel = {}
        for p in hp.pins:
            sp = split_signal(p.signal)
            if sp is not None:
                sel[(sp[1], sp[2])] = p.pad
        skipped = self.pin_table.load_selection(sel)
        msg = f"已从 {Path(chosen).name} 载入 {len(sel) - len(skipped)} 个引脚分配到表格（还没写入任何文件）。"
        if skipped:
            msg += "\n\n以下条目在当前 SDK 中不可用，已忽略：\n" + "\n".join(skipped[:12])
        self.info("已载入", msg)

    def _edit_pins_in_vscode(self) -> None:
        """用 VS Code 打开 .hpmpc：装了官方插件会直接进入图形化引脚 / 时钟编辑器，没装就先装。"""
        b = self._selected_board()
        hpf = board_hpmpc(b.board_dir) if b is not None and b.custom else None
        hp = str(hpf) if hpf else ""
        code = self.state.vscode().code_cmd
        if not code or not Path(code).is_file():
            self.warn("未找到 VS Code", "没有检测到 code.cmd。")
            return
        if not hp:
            if b is None or not b.custom:
                self.info("提示", "SDK 评估板的目录不修改。请先在引脚表里「另存为新板卡方案」，再用官方插件编辑。")
                return
            self.info("提示", f"板卡方案 {b.name} 还没有引脚文件。将用 VS Code 打开方案目录：请在引脚插件侧栏新建工程（芯片选 {b.soc}），保存后回来点「从 .hpmpc 载入...」。")
            self._open_in_vscode(Path(b.board_dir))
            return
        installed = self._pinmux_ext_installed(code)
        if not installed:
            if not self.ask("安装引脚插件", f"需要先在 VS Code 安装先楫官方插件 {PINMUX_EXTENSION_ID}（HPM Pinmux Tool）。现在安装？"):
                return

        def _task(c):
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
                "插件打开后在图形界面里改引脚并保存（Ctrl+S）。\n\n改完回到这里点「从 .hpmpc 载入...」，在引脚表里确认后再生成。"
                "\n\n注意：插件自己的「生成代码」只输出一个整体的 init_pins()，不要用它覆盖板卡目录里的 pinmux.c。",
            )

        self.run_task("vscode_ext", "准备 HPM 引脚插件", _task, _done, [self.btn_pin_edit])

    def _pinmux_ext_installed(self, code: str) -> bool:
        ext_dir = self.state.vscode().extensions_dir
        if ext_dir and Path(ext_dir).is_dir():
            return any(p.name.lower().startswith(PINMUX_EXTENSION_ID.lower() + "-") for p in Path(ext_dir).iterdir())
        return False

    def _on_board_changed(self, _idx: int) -> None:
        b = self._selected_board()
        if b is None:
            self.lbl_board.setText("")
        else:
            ram = f"外部 RAM：{b.on_board_ram.upper()}" if b.on_board_ram else "无外部 RAM"
            kind = "战队板卡方案" if b.custom else "SDK 评估板（引脚是评估板的）"
            self.lbl_board.setText(f"{kind} | SoC {b.soc} | {ram} | OpenOCD：soc/{b.openocd_soc}.cfg + probes/{b.openocd_probe}.cfg")
        self._load_pin_table()
        self._refresh_build_types()
        self._load_samples()
        if hasattr(self, "chk_teamlib"):
            self._check_teamlib()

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



    def _mode(self) -> str:
        return "copy" if self._mode_group.checkedId() == 1 else "new"

    def _on_mode_changed(self) -> None:
        copy = self._mode() == "copy"
        self._auto_name = self.ed_new_name.text().strip()  # 切换模式后工程名按新模式重新建议
        self.new_panel.setVisible(not copy)
        self.copy_panel.setVisible(copy)
        if copy:
            self._check_template()
        else:
            self._on_source_changed()

    def _toggle_advanced(self, on: bool) -> None:
        self.adv_panel.setVisible(on)
        self.btn_adv.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

    def _source(self) -> str:
        if self._mode() == "copy":
            return "template"
        return "sample" if self._src_group.checkedId() == 1 else "blank"

    def _on_source_changed(self) -> None:
        sample = self._source() == "sample"
        for w in (self.cb_sample, self.chk_all_samples, self.lbl_sample):
            w.setEnabled(sample)
        if sample:
            self._on_sample_changed(self.cb_sample.currentIndex())
        elif self._mode() == "new":
            self._set_auto_name("my_hpm_app")

    def _browse_template(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择战队工程目录（SES 或 CMake 工程）", self.dialog_dir(self.ed_tpl.text().strip()))
        if chosen:
            self.ed_tpl.setText(chosen)
            self._auto_name = self.ed_new_name.text().strip()  # 换了工程：工程名跟着换成新工程的名字
            self._check_template()

    def _default_teamlib_ref(self) -> str:
        """参考工程默认取板卡方案的来源工程（导入时记录）；没有记录时用上次选的。"""
        b = self._selected_board()
        if b is not None and b.custom:
            src = read_board_note(b.board_dir).get("source") or ""
            if src:
                sp = Path(src)
                if sp.parent.name.lower() == "boards":
                    proj = sp.parents[2] if sp.parents[1].name.lower() == "sdk_support" else sp.parents[1]
                    if proj.is_dir():
                        return str(proj)
        return load_prefs().get("teamlib_ref", "") or self.ed_tpl.text().strip()

    def _browse_teamlib_ref(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择参考战队工程（SES 或 CMake，用它编译的战队库文件与配置头文件）", self.dialog_dir(self.ed_teamlib_ref.text().strip()))
        if chosen:
            self.ed_teamlib_ref.setText(chosen)
            self._check_teamlib()

    def _check_teamlib(self) -> None:
        on = self.chk_teamlib.isChecked()
        for w in (self.ed_teamlib_ref, self.btn_teamlib_ref, self.lbl_teamlib):
            w.setVisible(on)
        if not on:
            return
        if not self.ed_teamlib_ref.text().strip():
            self.ed_teamlib_ref.setText(self._default_teamlib_ref())
        ref = self.ed_teamlib_ref.text().strip()
        self.lbl_teamlib.setStyleSheet("")
        if not ref:
            self._teamlib_plan, self._teamlib_key = None, ""
            self.lbl_teamlib.setText("选一个战队工程作参考：只带它实际编译的库文件（全部带上会编不过），配置头文件也从它复制。")
            return
        key = f"{ref}|{self.ed_libs.text().strip()}"
        if key == self._teamlib_key and self._teamlib_plan is not None:
            return
        try:
            plan = plan_team_libs(ref, self._lib_dirs())
        except Exception as exc:  # noqa: BLE001
            self._teamlib_plan, self._teamlib_key = None, ""
            self.lbl_teamlib.setText(f"[不可用] {exc}")
            self.lbl_teamlib.setStyleSheet("color: #CF222E;")
            return
        self._teamlib_plan, self._teamlib_key = plan, key
        self.lbl_teamlib.setText(plan.summary)
        if plan.warnings:
            self.lbl_teamlib.setStyleSheet("color: #9A6700;")

    def _add_lib_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择包含 robofusionlib 等战队库的仓库目录", self.dialog_dir())
        if chosen:
            cur = [x for x in self.ed_libs.text().split(";") if x.strip()]
            if chosen not in cur:
                cur.append(chosen)
            self.ed_libs.setText(";".join(cur))
            self._copy_info = {}
            self._check_template()

    def _lib_dirs(self) -> list[str]:
        return [x.strip() for x in self.ed_libs.text().split(";") if x.strip()]

    def _analyze_copy_source(self, tpl: str) -> dict:
        """复刻模式：识别工程类型、板卡目录、战队库（全部自动）。结果缓存在 self._copy_info。"""
        sdk = self._selected_sdk()
        info: dict = {"tpl": tpl, "libs": list(self._lib_dirs())}
        emp = find_ses_main_project(tpl)
        info["ses"] = emp is not None
        board_dir = find_project_board(tpl)
        info["board_dir"] = board_dir
        if board_dir is not None:
            info["library_board"] = find_library_board_by_source(board_dir)
        if emp is not None:
            if sdk is None:
                raise ValueError("请先选择 sdk_env")
            info["plan_text"] = plan_ses_project(emp, sdk.hpm_sdk_base).summary
            return info
        plan = plan_team_template(tpl, info["libs"])
        if plan.missing:  # 子模块没拉取：自动在附近找
            extra = [str(d) for d in discover_lib_dirs(tpl, template_needed_libs(tpl))]
            info["libs"] = list(dict.fromkeys(info["libs"] + extra))
            plan = plan_team_template(tpl, info["libs"])
        info["plan"] = plan
        return info

    def _check_template(self) -> None:
        tpl = self.ed_tpl.text().strip()
        self.lbl_tpl.setStyleSheet("")
        if not tpl:
            self.lbl_tpl.setText("选一个战队工程文件夹，板卡、引脚、下载器、编译类型和战队库都会自动识别。")
            return
        try:
            info = self._analyze_copy_source(tpl)
        except Exception as exc:  # noqa: BLE001
            self._copy_info = {}
            self.lbl_tpl.setText(f"[不可用] {exc}")
            self.lbl_tpl.setStyleSheet("color: #CF222E;")
            return
        self._copy_info = info
        lines = []
        bd = info.get("board_dir")
        lb = info.get("library_board")
        if bd is None:
            lines.append("! 工程里没找到板卡目录，将使用上面「新建工程」里选的板卡")
        elif lb is not None:
            lines.append(f"✔ 板卡：{Path(bd).name}（板卡方案里已有：{lb.name}）")
        else:
            lines.append(f"✔ 板卡：{Path(bd).name}（生成时自动导入为板卡方案）")
        warn = False
        if info["ses"]:
            lines.append("SES 工程，将转换为 CMake 工程：")
            lines += ["  " + x for x in info["plan_text"].splitlines()]
            warn = "! " in info["plan_text"]
        else:
            plan = info["plan"]
            lines += [f"✔ ../{k} ← {v}" for k, v in plan.sibling_sources.items()]
            lines += [f"✘ ../{k} 找不到或不完整：请在高级选项「战队库目录」里添加包含它的仓库" for k in plan.missing]
            lines += [f"! {w}" for w in plan.warnings]
            warn = bool(plan.warnings)
            if plan.missing:
                self.lbl_tpl.setStyleSheet("color: #CF222E;")
        if not self.lbl_tpl.styleSheet() and warn:
            self.lbl_tpl.setStyleSheet("color: #9A6700;")
        self.lbl_tpl.setText("\n".join(lines))
        name = Path(tpl).name if not info["ses"] else Path(tpl).parent.name
        if name.lower() in ("rm2025_hpm", "hpm", "core0") and Path(tpl).parent.name:
            name = Path(tpl).parent.name
        self._set_auto_name(name + "_vscode" if info["ses"] else name)

    def _set_auto_name(self, name: str) -> None:
        name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name).strip("_") or "my_hpm_app"
        cur = self.ed_new_name.text().strip()
        if not cur or cur == getattr(self, "_auto_name", ""):
            self.ed_new_name.setText(name)
        self._auto_name = name

    def _resolve_copy_board(self, sdk: HpmSdkInstallation) -> tuple[Optional[HpmBoard], str]:
        """复刻：工程自带板卡 → 已导入过就复用方案，否则自动导入。返回 (板卡, 说明)。"""
        info = self._copy_info
        bd = info.get("board_dir")
        if bd is None:
            return self._selected_board(), ""
        lb = info.get("library_board")
        if lb is not None:
            return lb, f"板卡使用已有方案 {lb.name}"
        taken = {b.name for b in list_library_boards()} | {b.name for b in list_hpm_boards(sdk.hpm_sdk_base)}
        base = Path(bd).name
        name = unique_board_name(base if base.lower().startswith("wpie") else f"wpie_{base}", taken)
        res = import_board_dir(bd, sdk.hpm_sdk_base, name=name)
        return res.board, f"板卡 {Path(bd).name} 已导入为方案 {res.board.name}" + ("：" + "；".join(res.notes) if res.notes else "")

    def _create_project(self) -> None:
        sdk = self._selected_sdk()
        if sdk is None:
            self.warn("提示", "请先在页面顶部选择 sdk_env。")
            return
        mode = self._mode()
        source = self._source()
        tpl = self.ed_tpl.text().strip() if mode == "copy" else ""
        if mode == "copy":
            if not tpl or not Path(tpl).exists():
                self.warn("提示", "请先选择要复刻的战队工程。")
                return
            if self._copy_info.get("tpl") != tpl:
                self._check_template()
            if not self._copy_info:
                self.warn("工程不可用", self.lbl_tpl.text())
                return
            plan = self._copy_info.get("plan")
            if plan is not None and plan.missing:
                self.warn("缺少战队库", "以下库找不到或不完整，请在高级选项「战队库目录」里添加包含它们的仓库：\n" + "\n".join(f"../{k}" for k in plan.missing))
                return
        board = self._selected_board()
        if mode == "new" and board is None:
            self.warn("提示", "请选择板卡。")
            return
        if mode == "new" and self._pin_errors():
            self.warn("引脚有冲突", "请先改掉引脚表里标红的分配：\n" + "\n".join(self._pin_errors()))
            return
        sample = self._selected_sample() if source == "sample" else None
        if source == "sample" and sample is None:
            self.info("提示", "请选择一个 SDK 例程（列表还在读取时请稍候）。")
            return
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
        if sample is not None and not sample.supported:
            if not self.ask("例程可能不支持该板卡", f"{sample.name}：{sample.reason}\n\n仍然创建？", danger=True):
                return
        build_type = self.cb_build.currentData() or "flash_xip"
        rules = getattr(self, "_rules", None)
        if rules is not None and board is not None and mode == "new":
            avail = available_build_types(board, rules, sdk.hpm_sdk_base, sample.excluded_targets if sample else [])
            if build_type not in avail:
                build_type = default_build_type(board, rules, avail)
        mw = [k for k, c in self.chk_mw.items() if c.isChecked()] if mode == "new" else []
        team_plan = None
        if mode == "new" and self.chk_teamlib.isChecked():
            self._check_teamlib()
            team_plan = self._teamlib_plan
            if team_plan is None:
                self.warn("战队库不可用", self.lbl_teamlib.text() or "请选择参考战队工程。")
                return
            if team_plan.needs_freertos and "freertos" not in mw:
                mw.append("freertos")
        localize = self.chk_localize.isChecked()
        pin_t = self.pin_table.table() if mode == "new" else None
        pin_sel = self.pin_table.selection() if mode == "new" else None
        pins_mod = mode == "new" and self.pin_table.is_modified()
        if mode == "copy":
            bd = self._copy_info.get("board_dir")
            board_txt = Path(bd).name + "（工程自带）" if bd else (board.name if board else "?")
            summary = f"复刻：{tpl}\n板卡：{board_txt}\n位置：{dest}"
        else:
            src_txt = f"SDK 例程 {sample.name}" if sample else "空白工程"
            mw_txt = "、".join(MIDDLEWARES[k].title for k in mw) or "无"
            pin_txt = "已修改（只写进新工程）" if pins_mod else "与板卡方案一致"
            lib_txt = f"附带（参考 {team_plan.ref_project.name}，{len(team_plan.sources)} 个文件，git 子模块）" if team_plan else "不附带"
            summary = f"板卡：{board.name}（{board.soc}）\n引脚：{pin_txt}\n来源：{src_txt}\n中间件：{mw_txt}\n战队库：{lib_txt}\n编译类型：{build_type}\n位置：{dest}"
        if localize:
            summary += "\nSDK：复制进工程（约 10 MB，需要 1 分钟左右）"
        if not self.ask("确认生成工程", summary + "\n\n继续？"):
            return
        save_prefs(
            board=board.name if board else "",
            mode=mode,
            template_dir=self.ed_tpl.text().strip(),
            lib_dirs=self.ed_libs.text().strip(),
            new_parent=parent,
            middleware={k: c.isChecked() for k, c in self.chk_mw.items()},
            teamlib=self.chk_teamlib.isChecked(),
            teamlib_ref=self.ed_teamlib_ref.text().strip(),
            localize=localize,
        )
        probe = probe_label(self.cb_probe)
        portable = self.chk_portable.isChecked()
        mgr = self.backup_mgr
        libs = list(self._copy_info.get("libs", self._lib_dirs())) if mode == "copy" else self._lib_dirs()
        open_after = self.chk_open_after.isChecked()

        def _task(c):
            b = board
            extra_notes: list[str] = []
            if mode == "copy":
                b, msg = self._resolve_copy_board(sdk)
                if msg:
                    extra_notes.append(msg)
                if b is None:
                    raise ValueError("没有可用的板卡：工程里没找到板卡目录，请在「新建工程」里先选一块板卡")
            c.check_cancel()
            res = create_project(
                sdk.hpm_sdk_base, b, parent, name, source=source, sample=sample, template_dir=tpl or None, lib_dirs=libs, middleware=mw,
                pin_table=pin_t, pin_selection=pin_sel, team_libs=team_plan,
            )
            res.notes[:0] = extra_notes
            c.check_cancel()
            bt = res.build_type or build_type
            if localize:
                c.log("正在把 SDK 库复制进工程（官方 localize_sdk.py，约 1 分钟）...")
                try:
                    lr = localize_project(res.project_dir, sdk, res.board.name, bt, res.secondary_core_dir, cancel=c.cancel)
                    res.notes += lr.notes
                except Exception as exc:  # noqa: BLE001  工程本身已经生成好，复制 SDK 失败只提示
                    res.notes.append(f"[注意] 没有把 SDK 复制进工程：{exc}")
                c.check_cancel()
            files = generate_hpm_vscode_project_config(
                res.project_dir, sdk, res.board, probe, portable_mode=portable, backup_mgr=mgr, build_type=bt, secondary_core_dir=res.secondary_core_dir
            )
            c.check_cancel()
            c.log("正在执行 CMake 配置（生成 compile_commands.json，VS Code 打开后代码提示直接可用）...")
            note = configure_for_clangd(res.project_dir, files, cancel=c.cancel)
            if note:
                res.notes.append(note)
            return res, files

        def _done(payload) -> None:
            res, files = payload
            self.files_changed()
            self.project_created.emit(str(res.project_dir))
            self._reload_boards(select=res.board.name if mode == "new" else (self._selected_board().name if self._selected_board() else ""))
            self.log(f"已新建 HPM 工程：{res.project_dir}（BOARD={files['board']}，HPM_BUILD_TYPE={files['build_type']}）")
            if open_after:
                self._open_in_vscode(res.project_dir)
            notes = "\n".join(f"- {n}" for n in res.notes)
            self.info(
                "生成完成",
                f"工程：{res.project_dir}\n\n{notes}\n\n在 VS Code 里：编译（默认 F7）、编译并烧录（默认 F8）、编译 + 烧录 + 调试（F5）。首次编译会自动执行 CMake 配置。",
            )

        def _err(exc: BaseException, _t: str) -> None:
            self.warn("生成失败", str(exc))

        self.run_task("project_write", "新建 HPM 工程", _task, _done, [self.btn_new], _err)

    def _refresh_build_types(self) -> None:
        b = self._selected_board()
        sdk = self._selected_sdk()
        prev = self.cb_build.currentData()
        self.cb_build.clear()
        rules = getattr(self, "_rules", None)
        if b is None or sdk is None or rules is None:
            self.cb_build.addItem("flash_xip — " + BUILD_TYPE_DESC["flash_xip"], userData="flash_xip")
            return
        s = self._selected_sample() if self._source() == "sample" else None
        avail = available_build_types(b, rules, sdk.hpm_sdk_base, s.excluded_targets if s else [])
        dft = default_build_type(b, rules, avail)
        for bt in avail:
            tag = "（默认）" if bt == dft else ""
            self.cb_build.addItem(f"{bt}{tag} — {BUILD_TYPE_DESC.get(bt, '')}", userData=bt)
        want = prev if prev in avail else dft
        self.cb_build.setCurrentIndex(max(0, avail.index(want) if want in avail else 0))



__all__ = ["HpmNewProjectTab"]
