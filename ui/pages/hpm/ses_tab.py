"""HPM 子页「老 SES 工程」：继续用 emBuild 编译，VS Code 负责写代码（compile_commands.json + .clangd），可选生成烧录 / 调试任务。

烧录与调试用的 OpenOCD 脚本直接取自 .emProject 里 SES 的 GDB Server 命令行（probes / soc / boards 三份），
和在 SES 里点 Download 时完全一样；命令行里没写时才用这里选的板卡与下载器。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from core.hpm.board import HpmBoard
from core.hpm.ses import (
    detect_ses_installations,
    generate_ses_clangd_and_compile_commands,
    generate_ses_vscode_tasks_and_launch,
    parse_emproject,
    ses_openocd_cfgs,
)
from core.project_verify import ProjectVerifyResult, format_verify_message, verify_project_build_and_clangd
from ui.common import AppContext, DropLineEdit, button_row, group, hint_label, option_checkbox
from ui.pages.hpm.common import HpmTabBase, board_choices, probe_combo, probe_label


class HpmSesTab(HpmTabBase):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(
            hint_label(
                "适用于还要继续用 SES / emBuild 编译的老工程：自动提取源码、宏、头文件与本机 SES 标准库，生成 compile_commands.json（自动加入 .gitignore）"
                "和通用 .clangd，VS Code 里代码提示、跳转直接可用。想彻底换成 CMake 工程，请用「新建 / 复刻工程」子页的「复刻」。"
            )
        )
        box = group("SES 工程")
        sg = QGridLayout(box)
        self.ed_emp = DropLineEdit()
        self.ed_emp.setPlaceholderText("拖入或选择 SES 工程文件（*.emProject）")
        self.ed_emp.textChanged.connect(lambda _t: self._show_ses_cfgs())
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
        self.cb_board = QComboBox()
        self.cb_probe = probe_combo()
        self.lbl_cfgs = hint_label("")
        sg.addWidget(QLabel(".emProject 文件："), 0, 0)
        sg.addWidget(self.ed_emp, 0, 1)
        sg.addWidget(btn_emp, 0, 2)
        sg.addWidget(QLabel("总仓根目录(可选)："), 1, 0)
        sg.addWidget(self.ed_ses_mono, 1, 1)
        sg.addWidget(btn_ses_mono, 1, 2)
        sg.addWidget(QLabel("本机 SES 目录："), 2, 0)
        sg.addWidget(self.cb_ses, 2, 1)
        sg.addWidget(self.cb_cfg, 2, 2)
        sg.addWidget(QLabel("烧录 / 调试脚本："), 3, 0)
        sg.addWidget(self.lbl_cfgs, 3, 1, 1, 2)
        sg.addWidget(QLabel("备用板卡："), 4, 0)
        sg.addWidget(self.cb_board, 4, 1, 1, 2)
        sg.addWidget(QLabel("下载器："), 5, 0)
        sg.addWidget(self.cb_probe, 5, 1, 1, 2)
        box_t, self.chk_ses_tasks = option_checkbox("同步生成/合并 tasks.json 与 launch.json", "无回显编译摘要 + 烧录任务 + CDT GDB 调试；保留已有条目", True)
        box_sp, self.chk_ses_portable = option_checkbox("团队可共享模式（零盘符硬编码）", "使用 ${config:embedded.seggerEmBuildPath} / ${config:embedded.riscvGdbPath}", True)
        sg.addWidget(box_t, 6, 0, 1, 3)
        sg.addWidget(box_sp, 7, 0, 1, 3)
        sg.setColumnStretch(1, 1)
        layout.addWidget(box)
        self.btn_ses = QPushButton("生成 compile_commands.json + .clangd")
        self.btn_ses.setObjectName("PrimaryBtn")
        self.btn_ses.clicked.connect(self._apply_ses)
        self.btn_ses_verify = QPushButton("一键试编 + clangd 零红线验收")
        self.btn_ses_verify.clicked.connect(self._verify_ses)
        layout.addWidget(button_row(self.btn_ses, self.btn_ses_verify))
        layout.addStretch()

        self.state.hpm_sdk_selected.connect(self._populate_boards)
        self._populate_boards()
        self._show_ses_cfgs()
        self.run_task("ses_scan", "探测 SEGGER Embedded Studio 安装目录", lambda c: detect_ses_installations(), self._populate_ses)

    # ------------------------------------------------------------------
    def set_project(self, path: str) -> None:
        self.ed_emp.setText(path)

    def _populate_boards(self) -> None:
        self.cb_board.clear()
        for text, b in board_choices(self._selected_sdk()):
            self.cb_board.addItem(text, userData=b)
        if not self.cb_board.count():
            self.cb_board.addItem("HPM6750 (双核 / EVK2)（未选 sdk_env 时的内置默认）", userData=None)

    def _board(self):
        d = self.cb_board.currentData()
        return d if isinstance(d, HpmBoard) else "HPM6750 (双核 / EVK2)"

    def _show_ses_cfgs(self) -> None:
        emp = self.ed_emp.text().strip()
        self.lbl_cfgs.setStyleSheet("")
        if not emp or not Path(emp).is_file():
            self.lbl_cfgs.setText("选好 .emProject 后显示（取自 SES 工程的 GDB Server 命令行）")
            return
        try:
            cmdline = parse_emproject(emp, config_name=self.cb_cfg.currentText() or "Debug").openocd_cmdline
        except Exception as exc:  # noqa: BLE001
            self.lbl_cfgs.setText(f"读取失败：{exc}")
            return
        probe, soc, board = ses_openocd_cfgs(cmdline)
        if soc and board:
            self.lbl_cfgs.setText(f"{probe or '(下载器按下面的选择)'} + {soc} + {board}（与 SES 相同，下面的备用板卡不生效）")
        else:
            self.lbl_cfgs.setText("SES 工程里没有写 OpenOCD 命令行：使用下面选的备用板卡与下载器")
            self.lbl_cfgs.setStyleSheet("color: #9A6700;")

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
        chip_key = self._board()
        probe = probe_label(self.cb_probe)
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
            self.info("SES 试编与 clangd 验收结果", format_verify_message(res, "SES 编译"))

        self.run_task(
            "build",
            "SES 试编 + clangd 零红线验收",
            lambda c: verify_project_build_and_clangd(
                Path(emp).parent, clangd_path=clangd, emproject_path=emp, ses_embuild_path=embuild, cmake_preset=cfg, log_cb=c.log, cancel=c.cancel
            ),
            _done,
            [self.btn_ses_verify],
        )


__all__ = ["HpmSesTab"]
