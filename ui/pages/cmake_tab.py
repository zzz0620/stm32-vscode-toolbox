"""子页 5.1：CubeMX CMake 工程配置、试编验收与共享库上下文切换。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.chip_db import guess_openocd_target
from core.cmake_ops import detect_project_name_and_chip, inject_cmake_lists, scan_user_sources
from core.project_verify import ProjectVerifyResult, verify_project_build_and_clangd
from core.stm32_workspace import (
    configure_shared_lib_clangd,
    detect_freertos_and_rtt,
    find_svd_for_chip,
    generate_clangd_for_cmake,
    generate_stm32_workspace_settings,
    generate_vscode_tasks_and_launch,
    inspect_project_health,
    read_shared_lib_clangd_target,
)
from ui.common import AppContext, BasePage, button_row, group, hint_label, make_table, option_checkbox, set_status_item


def verify_message(res: ProjectVerifyResult, build_title: str) -> str:
    files = ", ".join(res.clangd_checked_files) or "无"
    tag = "全部通过" if res.ok else "存在未通过项"
    clangd_txt = "0 errors（零红线）" if res.clangd_ok else f"{res.clangd_error_count} 个错误"
    return f"验收结果：{tag}\n\n1. {build_title}：{res.build_summary}\n2. clangd 抽检（{files}）：{clangd_txt}\n\nclangd 详情：\n{res.clangd_output}"


class CMakeTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        grid = QGridLayout()
        self.ed_dir = QLineEdit()
        self.ed_dir.setPlaceholderText("选择 CubeMX 生成的 CMake 工程根目录（含 CMakeLists.txt）")
        self.ed_dir.editingFinished.connect(self._on_dir_changed)
        btn_dir = QPushButton("浏览工程...")
        btn_dir.clicked.connect(self._browse_project)
        self.ed_mono = QLineEdit()
        self.ed_mono.setPlaceholderText("可选：多板总仓根目录（填写后合并写入总仓 .vscode/；留空=写入当前工程）")
        btn_mono = QPushButton("选总仓...")
        btn_mono.clicked.connect(lambda: self._pick_dir(self.ed_mono, "选择多板 Monorepo 总仓根目录"))
        self.ed_name = QLineEdit()
        self.ed_chip = QLineEdit()
        self.ed_chip.setPlaceholderText("例如 STM32H743VITx（决定 OpenOCD target 脚本）")
        self.ed_user_dirs = QLineEdit("User,App,BSP")
        self.cb_probe = QComboBox()
        self.cb_probe.addItems(["DAP-Link", "ST-Link"])
        self.ed_svd = QLineEdit()
        self.ed_svd.setPlaceholderText("可选，留空则在工具库 / Packs 中自动匹配 .svd")
        rows = [
            ("CMake 工程目录：", self.ed_dir, btn_dir),
            ("总仓根目录(可选)：", self.ed_mono, btn_mono),
            ("工程目标名：", self.ed_name, None),
            ("芯片型号：", self.ed_chip, None),
            ("自建源码目录：", self.ed_user_dirs, None),
            ("默认下载器：", self.cb_probe, None),
            ("SVD 路径：", self.ed_svd, None),
        ]
        for r, (label, w, btn) in enumerate(rows):
            grid.addWidget(QLabel(label), r, 0)
            if btn is None:
                grid.addWidget(w, r, 1, 1, 2)
            else:
                grid.addWidget(w, r, 1)
                grid.addWidget(btn, r, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        specs = [
            ("inject", "扫描自建目录 .c/.h 写入 CMakeLists.txt", "新增业务文件自动参与编译，不用手改 CMake", True),
            ("clangd", "生成 .clangd", "剔除 GCC 专用编译参数，屏蔽 Drivers/.* 官方库孤立头文件假红线", True),
            ("vscode", "生成/合并 .vscode/settings + tasks + launch", "保留你已有的任务与调试配置；隐藏底栏误触运行按钮；F5 liveWatch/SVD", True),
            ("portable", "团队可共享模式（零盘符硬编码）", "仓库里只写 ${config:...} 占位符，适合提交 Git 全队共用", True),
            ("rtos", "开启 FreeRTOS 线程视图", "F5 调试时查看所有任务状态与栈剩余水位", False),
            ("rtt", "开启 SEGGER RTT 高速日志", "通过 SWD 调试线输出无阻塞日志，不占串口", False),
        ]
        self.chk = {}
        for key, title, effect, checked in specs:
            box, c = option_checkbox(title, effect, checked)
            layout.addWidget(box)
            self.chk[key] = c

        self.btn_apply = QPushButton("一键执行 CubeMX CMake 工程配置")
        self.btn_apply.setObjectName("PrimaryBtn")
        self.btn_apply.clicked.connect(self._apply)
        self.btn_verify = QPushButton("一键试编 + clangd 零红线验收")
        self.btn_verify.clicked.connect(self._verify)
        btn_health = QPushButton("重新体检当前工程")
        btn_health.clicked.connect(self.refresh_health)
        layout.addWidget(button_row(self.btn_apply, self.btn_verify, btn_health))

        health_box = group("工程 6 项健康状态（只读）")
        hl = QVBoxLayout(health_box)
        self.tbl_health = make_table(["检查项", "状态", "现状", "影响与说明"], stretch_cols=(3,), min_height=215)
        hl.addWidget(self.tbl_health)
        layout.addWidget(health_box)

        slib_box = group("Monorepo 平级共享库 .clangd 上下文一键切换")
        sg = QGridLayout(slib_box)
        self.ed_slib = QLineEdit()
        self.ed_slib.setPlaceholderText("选择平级共享库目录（不属于任何一块板子的公共代码）")
        b1 = QPushButton("选共享库...")
        b1.clicked.connect(self._browse_slib)
        self.ed_sdb = QLineEdit()
        self.ed_sdb.setPlaceholderText("选择目标板子 compile_commands.json 所在目录（如 <板子>/build/Debug）")
        b2 = QPushButton("选编译库目录...")
        b2.clicked.connect(lambda: self._pick_dir(self.ed_sdb, "选择 compile_commands.json 所在目录"))
        self.cb_arch = QComboBox()
        self.cb_arch.addItems(["ARM (STM32)", "RISC-V (HPM)"])
        self.btn_slib = QPushButton("切换共享库上下文")
        self.btn_slib.setObjectName("PrimaryBtn")
        self.btn_slib.clicked.connect(self._apply_slib)
        self.lbl_slib = hint_label("当前指向：未选择共享库")
        sg.addWidget(QLabel("共享库目录："), 0, 0)
        sg.addWidget(self.ed_slib, 0, 1)
        sg.addWidget(b1, 0, 2)
        sg.addWidget(QLabel("参考编译库："), 1, 0)
        sg.addWidget(self.ed_sdb, 1, 1)
        sg.addWidget(b2, 1, 2)
        sg.addWidget(QLabel("目标架构："), 2, 0)
        sg.addWidget(self.cb_arch, 2, 1, 1, 2)
        sg.addWidget(button_row(self.btn_slib), 3, 0, 1, 3)
        sg.addWidget(self.lbl_slib, 4, 0, 1, 3)
        sg.setColumnStretch(1, 1)
        layout.addWidget(slib_box)
        layout.addStretch()

        self.state.svd_downloaded.connect(lambda p: self.ed_svd.setText(p) if not self.ed_svd.text().strip() else None)
        self.state.probe_detected.connect(lambda p: self.cb_probe.setCurrentText("ST-Link" if p == "stlink" else "DAP-Link"))

    # ------------------------------------------------------------------
    def _pick_dir(self, edit: QLineEdit, title: str) -> None:
        chosen = QFileDialog.getExistingDirectory(self, title, self.dialog_dir(edit.text().strip() or self.ed_dir.text().strip()))
        if chosen:
            edit.setText(chosen)

    def _browse_project(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择 CubeMX CMake 工程目录", self.dialog_dir(self.ed_dir.text().strip()))
        if chosen:
            self.ed_dir.setText(chosen)
            self._on_dir_changed()

    def _on_dir_changed(self) -> None:
        proj = self.ed_dir.text().strip()
        if not proj or not Path(proj).is_dir():
            return
        name, chip = detect_project_name_and_chip(proj)
        self.ed_name.setText(name)
        self.ed_chip.setText(chip)
        roots = [self.state.install_root() / "svd"]
        if self.state.env_report and self.state.env_report.keil.packs_dir:
            roots.append(Path(self.state.env_report.keil.packs_dir))

        mono = self.ed_mono.text().strip() or None  # 控件只能在主线程读取
        if proj != getattr(self, "_last_dir", None):
            # 只有真的换了工程才清空上一个工程的 SVD；焦点离开输入框不会清掉手填的路径
            self._last_dir = proj
            self.ed_svd.clear()

        def _task(_c):
            return find_svd_for_chip(chip, roots) if chip else "", detect_freertos_and_rtt(proj), inspect_project_health(proj, mono)

        def _done(res) -> None:
            if self.ed_dir.text().strip() != proj:
                # 期间用户已切换到另一个工程：丢弃旧结果并重新识别当前工程
                self._on_dir_changed()
                return
            svd, (rtos, rtt), health = res
            if svd and not self.ed_svd.text().strip():
                self.ed_svd.setText(svd)
            self.chk["rtos"].setChecked(rtos)
            self.chk["rtt"].setChecked(rtt)
            self._render_health(health)

        # 若上一个识别任务仍在运行，本次会被拒绝；上一个任务结束时 _done 发现工程已变化，会自动重新识别
        self.run_task("project_probe", "识别工程 SVD / RTOS 与健康状态", _task, _done)

    def refresh_health(self) -> None:
        proj = self.ed_dir.text().strip()
        if not proj or not Path(proj).is_dir():
            return
        mono = self.ed_mono.text().strip() or None

        def _done(items) -> None:
            if self.ed_dir.text().strip() != proj:
                self._on_dir_changed()
                return
            self._render_health(items)

        self.run_task("project_probe", "工程健康体检", lambda c: inspect_project_health(proj, mono), _done)

    def _render_health(self, items) -> None:
        st_map = {"ok": "正常", "warning": "注意", "missing": "缺失"}
        self.tbl_health.setRowCount(len(items))
        for row, item in enumerate(items):
            self.tbl_health.setItem(row, 0, QTableWidgetItem(item.name))
            st = QTableWidgetItem(st_map.get(item.status, item.status))
            set_status_item(st, item.status)
            self.tbl_health.setItem(row, 1, st)
            self.tbl_health.setItem(row, 2, QTableWidgetItem(item.detail))
            self.tbl_health.setItem(row, 3, QTableWidgetItem(item.impact))

    # ------------------------------------------------------------------
    def _apply(self) -> None:
        proj = self.ed_dir.text().strip()
        if not proj or not Path(proj).is_dir():
            self.warn("提示", "请先选择有效的 CubeMX CMake 工程目录。")
            return
        name = self.ed_name.text().strip() or detect_project_name_and_chip(proj)[0]
        chip = self.ed_chip.text().strip()
        target_cfg = guess_openocd_target(chip)
        if self.chk["vscode"].isChecked() and not target_cfg:
            self.warn("无法识别芯片", f"无法从「{chip or '空'}」识别 STM32 系列，请填写完整型号（如 STM32F407VGTx）。")
            return
        mono = self.ed_mono.text().strip() or None
        ws = Path(mono) if mono else Path(proj)
        plan = []
        if self.chk["inject"].isChecked():
            plan.append(f"{Path(proj) / 'CMakeLists.txt'}（只追加条目）")
        if self.chk["clangd"].isChecked():
            plan.append(str(Path(proj) / ".clangd"))
        if self.chk["vscode"].isChecked():
            plan.append(f"{ws / '.vscode'}\\settings.json / tasks.json / launch.json（与已有内容合并）")
        if not plan:
            self.info("提示", "没有勾选任何操作。")
            return
        if not self.ask("确认写入工程文件", "将修改以下文件（每个文件写入前都会自动备份）：\n\n" + "\n".join(plan)):
            return

        paths = self.state.paths
        user_dirs = tuple(x.strip() for x in self.ed_user_dirs.text().split(",") if x.strip())
        opts = {k: c.isChecked() for k, c in self.chk.items()}
        probe = "stlink" if self.cb_probe.currentText() == "ST-Link" else "cmsis-dap"
        svd = self.ed_svd.text().strip()
        mgr = self.backup_mgr

        def _task(c) -> list[str]:
            lines: list[str] = []
            if opts["inject"]:
                srcs, incs = scan_user_sources(proj, user_dirs=user_dirs)
                res = inject_cmake_lists(Path(proj) / "CMakeLists.txt", srcs, incs, backup_mgr=mgr)
                lines.append(
                    f"CMakeLists.txt：扫描 {len(srcs)} 个源文件 / {len(incs)} 个头文件目录，新增 {len(res['added_sources'])} 源码、{len(res['added_includes'])} 包含目录。"
                )
            c.check_cancel()
            if opts["clangd"]:
                lines.append(f"已生成 .clangd：{generate_clangd_for_cmake(proj, backup_mgr=mgr)}")
            if opts["vscode"]:
                s = generate_stm32_workspace_settings(
                    proj, paths.ninja, paths.openocd, paths.arm_bin, workspace_root=mono, portable_mode=opts["portable"], backup_mgr=mgr
                )
                t, l = generate_vscode_tasks_and_launch(
                    proj,
                    name,
                    paths.openocd,
                    target_cfg,
                    probe_type=probe,
                    svd_path=svd,
                    enable_rtos=opts["rtos"],
                    enable_rtt=opts["rtt"],
                    workspace_root=mono,
                    portable_mode=opts["portable"],
                    backup_mgr=mgr,
                )
                flags = [x for x, on in (("Monorepo 合并", bool(mono)), ("团队零硬编码", opts["portable"]), ("FreeRTOS 视图", opts["rtos"]), ("RTT", opts["rtt"])) if on]
                lines.append(f"已写入 {s.parent}：{s.name}, {t.name}, {l.name}" + (f"（{' + '.join(flags)}）" if flags else ""))
            return lines

        def _done(lines: list[str]) -> None:
            for ln in lines:
                self.log(ln)
            if opts["portable"] and opts["vscode"]:
                lines.append("\n[提示] 团队零硬编码模式：每位成员需在第 4 页把 cortex-debug.openocdPath / embedded.* 写入自己的全局 settings.json。")
            self.files_changed()
            self.refresh_health()
            self.info("配置完成", "\n".join(lines))

        self.run_task("project_write", "CubeMX CMake 工程配置", _task, _done, [self.btn_apply])

    def _verify(self) -> None:
        proj = self.ed_dir.text().strip()
        if not proj or not Path(proj).is_dir():
            self.warn("提示", "请先选择有效的 CubeMX CMake 工程目录。")
            return
        p = self.state.paths
        extra = [p.arm_bin, str(Path(p.ninja).parent) if p.ninja else ""]
        if self.state.env_report:
            extra += [str(Path(t.active_path).parent) for t in self.state.env_report.tools if t.active_path and t.name in ("cmake", "ninja", "arm-none-eabi-gcc")]
        clangd = p.clangd

        def _done(res: ProjectVerifyResult) -> None:
            self.log(f"一键验收：{res.build_summary} | clangd={res.clangd_error_count} errors")
            if res.build_output and not res.build_ok:
                self.log(res.build_output[-3000:])
            self.info("试编与 clangd 验收结果", verify_message(res, "编译"))

        self.run_task(
            "build",
            "一键试编 + clangd 零红线验收",
            lambda c: verify_project_build_and_clangd(proj, clangd_path=clangd, extra_path_dirs=extra, log_cb=c.log, cancel=c.cancel),
            _done,
            [self.btn_verify],
        )

    def _browse_slib(self) -> None:
        self._pick_dir(self.ed_slib, "选择共享库目录")
        lib = self.ed_slib.text().strip()
        if lib:
            self.lbl_slib.setText(f"当前指向：{read_shared_lib_clangd_target(lib) or '尚未生成 .clangd'}")

    def _apply_slib(self) -> None:
        lib, db = self.ed_slib.text().strip(), self.ed_sdb.text().strip()
        if not lib or not db:
            self.info("提示", "请先选择共享库目录和目标板子编译数据库目录。")
            return
        arch = "riscv" if self.cb_arch.currentIndex() == 1 else "arm"
        try:
            res = configure_shared_lib_clangd(lib, db, arch=arch, backup_mgr=self.backup_mgr)
        except Exception as exc:
            self.warn("切换失败", str(exc))
            return
        self.files_changed()
        self.lbl_slib.setText(f"当前指向：{res['compilation_database']} ({arch.upper()})")
        self.log(f"共享库上下文已切换：{res['clangd_path']} -> {res['compilation_database']}")
        self.info("切换完成", f"已更新：{res['clangd_path']}\n指向：{res['compilation_database']}\n在 VS Code 执行「clangd: Restart language server」后生效。")


__all__ = ["CMakeTab", "verify_message"]
