"""「STM32 工程」子页：旧 Keil (.uvprojx) 迁移、Keil → GCC 兼容体检与 CMSIS-DSP 编库。"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from core.chip_db import PROFILES_BY_MCPU
from core.keil_migrate import (
    KeilGccCompatReport,
    UvprojxInfo,
    build_cmsis_dsp_gcc_static_lib,
    generate_clangd_for_keil_mode_a,
    migrate_keil_to_cmake_mode_b,
    parse_uvprojx,
    scan_keil_gcc_compatibility,
)
from ui.common import MONO_STYLE, AppContext, BasePage, button_row, group, hint_label

AUTO_CORE = "自动识别（读取工程编译参数 / 芯片型号）"


class KeilTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        self.parsed: Optional[UvprojxInfo] = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        g = QGridLayout()
        self.ed_uv = QLineEdit()
        self.ed_uv.setPlaceholderText("选择旧 Keil 工程的 .uvprojx 文件")
        btn_uv = QPushButton("选择 .uvprojx...")
        btn_uv.clicked.connect(self._browse_uv)
        self.cb_target = QComboBox()
        self.cb_target.setToolTip("工程有多个 Target 时选择要迁移的那一个")
        btn_parse = QPushButton("解析 Keil 工程")
        btn_parse.setObjectName("PrimaryBtn")
        btn_parse.clicked.connect(self._parse)
        self.cb_core = QComboBox()
        self.cb_core.addItem(AUTO_CORE, userData="")
        for m in PROFILES_BY_MCPU:
            self.cb_core.addItem(m, userData=m)
        g.addWidget(QLabel("Keil 工程："), 0, 0)
        g.addWidget(self.ed_uv, 0, 1)
        g.addWidget(btn_uv, 0, 2)
        g.addWidget(QLabel("Target："), 1, 0)
        g.addWidget(self.cb_target, 1, 1)
        g.addWidget(btn_parse, 1, 2)
        g.addWidget(QLabel("Cortex-M 内核："), 2, 0)
        g.addWidget(self.cb_core, 2, 1, 1, 2)
        g.setColumnStretch(1, 1)
        layout.addLayout(g)
        # 切换 Target 立即重新解析；手改工程路径时作废旧的解析结果，避免迁移到错误的 Target
        self.cb_target.currentTextChanged.connect(lambda _t: self._parse() if self.parsed is not None else None)
        self.ed_uv.textChanged.connect(self._invalidate)

        self.txt = QPlainTextEdit()
        self.txt.setMinimumHeight(220)
        self.txt.setReadOnly(True)
        self.txt.setStyleSheet(MONO_STYLE)
        self.txt.setPlaceholderText("解析后在此显示芯片型号、宏定义、业务源码清单及跳过提示...")
        layout.addWidget(self.txt, stretch=1)

        a = group("模式 A（零侵入）：只在旧 Keil 工程根目录生成 .clangd")
        al = QVBoxLayout(a)
        al.addWidget(hint_label("不改旧工程任何代码与编译方式——继续用 Keil 编译烧录，同时在 VS Code 里获得补全与跳转。"))
        self.btn_a = QPushButton("执行模式 A：生成旧工程 .clangd")
        self.btn_a.setObjectName("PrimaryBtn")
        self.btn_a.clicked.connect(self._mode_a)
        al.addWidget(button_row(self.btn_a))
        layout.addWidget(a)

        b = group("模式 B（迁入 CMake）：把业务 .c / 头文件 / 宏合并进 CubeMX 新 CMakeLists.txt")
        bl = QVBoxLayout(b)
        bl.addWidget(hint_label("自动跳过 Keil 专属 .sct / ARMCC 启动汇编 / 未参与编译的文件；旧工程与新工程不在同一目录时自动换算相对路径。", "HintWarn"))
        row = QHBoxLayout()
        self.ed_cmake = QLineEdit()
        self.ed_cmake.setPlaceholderText("选择目标 CubeMX 生成的 CMakeLists.txt")
        btn_cm = QPushButton("浏览...")
        btn_cm.clicked.connect(self._browse_cmake)
        row.addWidget(self.ed_cmake, stretch=1)
        row.addWidget(btn_cm)
        bl.addLayout(row)
        self.btn_b = QPushButton("执行模式 B：合并写入 CMakeLists.txt")
        self.btn_b.setObjectName("PrimaryBtn")
        self.btn_b.clicked.connect(self._mode_b)
        self.btn_compat = QPushButton("Keil → GCC 兼容体检")
        self.btn_compat.clicked.connect(self._compat)
        self.btn_dsp = QPushButton("一键编库并链接 CMSIS-DSP (.a)")
        self.btn_dsp.clicked.connect(self._build_dsp)
        bl.addWidget(button_row(self.btn_b, self.btn_compat, self.btn_dsp))
        layout.addWidget(b)

    # ------------------------------------------------------------------
    def _invalidate(self, _text: str = "") -> None:
        self.parsed = None
        self.cb_target.blockSignals(True)
        self.cb_target.clear()
        self.cb_target.blockSignals(False)

    def set_project(self, path: str) -> None:
        """一键识别跳转过来时调用。"""
        self.ed_uv.setText(path)
        self._parse()

    def _browse_uv(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 Keil .uvprojx", self.dialog_dir(self.ed_uv.text().strip()), "Keil Project (*.uvprojx)")
        if chosen:
            self.ed_uv.setText(chosen)
            self._parse()

    def _browse_cmake(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择目标 CMakeLists.txt", self.dialog_dir(self.ed_cmake.text().strip()), "CMakeLists.txt (CMakeLists.txt)")
        if chosen:
            self.ed_cmake.setText(chosen)

    def _core_override(self) -> str:
        return str(self.cb_core.currentData() or "")

    def _parse(self) -> None:
        uv = self.ed_uv.text().strip()
        if not uv:
            return
        try:
            info = parse_uvprojx(uv, target_name=self.cb_target.currentText().strip())
        except Exception as exc:
            self.parsed = None
            self.warn("解析失败", f"{type(exc).__name__}: {exc}")
            return
        self.parsed = info
        if self.cb_target.count() != len(info.targets):
            self.cb_target.blockSignals(True)
            self.cb_target.clear()
            self.cb_target.addItems(info.targets)
            self.cb_target.setCurrentText(info.target_name)
            self.cb_target.blockSignals(False)
        lines = [
            f"工程根目录：{info.project_root}",
            f"Target：{info.target_name} | 芯片：{info.device} | mcpu：{info.mcpu or '未识别'} | OpenOCD：{info.openocd_target or '未识别'}",
            f"宏定义 ({len(info.defines)})：{', '.join(info.defines)}",
            f"Include 目录 ({len(info.include_paths)})：",
            *[f"  - {p}" for p in info.include_paths],
            f"业务源码 ({len(info.user_sources)} / 全部 {len(info.all_sources)})：",
            *[f"  - {s}" for s in info.user_sources],
        ]
        if info.warnings:
            lines += ["", "迁移提示："] + [f"  [!] {w}" for w in info.warnings]
        if info.skipped_files:
            lines += ["已跳过的文件："] + [f"  - {sf}" for sf in info.skipped_files]
        self.txt.setPlainText("\n".join(lines))
        self.log(f"Keil 工程解析成功：{info.device}（业务源码 {len(info.user_sources)} 个）")

    def _ensure_parsed(self) -> Optional[UvprojxInfo]:
        if self.parsed is None:
            self._parse()
        return self.parsed

    def _mode_a(self) -> None:
        info = self._ensure_parsed()
        if info is None:
            return
        override = self._core_override()
        if not (override or info.mcpu):
            self.warn("无法识别内核", f"无法从器件「{info.device}」识别 Cortex-M 内核，请在上方手动选择。")
            return
        target = Path(info.project_root) / ".clangd"
        if not self.ask("确认写入", f"将写入 {target}（已存在则先备份再覆盖）。继续？"):
            return
        gcc_bin = self.state.paths.arm_bin
        try:
            out = generate_clangd_for_keil_mode_a(
                info, arm_gcc_exe=str(Path(gcc_bin) / "arm-none-eabi-gcc.exe") if gcc_bin else "", backup_mgr=self.backup_mgr, mcpu_override=override
            )
        except Exception as exc:
            self.warn("生成失败", f"{type(exc).__name__}: {exc}")
            return
        self.files_changed()
        self.log(f"模式 A 完成：已生成 {out}")
        self.info("模式 A 完成", f"已在旧工程根目录生成 .clangd：\n{out}")

    def _mode_b(self) -> None:
        info = self._ensure_parsed()
        cm = self.ed_cmake.text().strip()
        if info is None:
            return
        if not cm or not Path(cm).is_file():
            self.warn("提示", "请先选择目标 CubeMX 生成的 CMakeLists.txt。")
            return
        if not self.ask("确认修改 CMakeLists.txt", f"将向 {cm} 追加业务源码、头文件目录与宏（只追加不删除，写入前自动备份）。继续？"):
            return

        def _done(res: dict) -> None:
            self.files_changed()
            msg = (
                f"已合并写入：{cm}\n新增业务源码：{len(res['added_sources'])} 个\n新增头文件目录：{len(res['added_includes'])} 个\n"
                f"新增宏定义：{len(res['added_defines'])} 个\n已跳过文件：{len(res['skipped_files'])} 个"
            )
            self.log(msg.replace("\n", " | "))
            self.info("模式 B 完成", msg)

        self.run_task("project_write", "Keil 模式 B 迁入 CMake", lambda c: migrate_keil_to_cmake_mode_b(info, cm, backup_mgr=self.backup_mgr), _done, [self.btn_b])

    def _compat(self) -> None:
        cm = self.ed_cmake.text().strip()
        proj = str(Path(cm).parent) if cm and Path(cm).is_file() else (self.parsed.project_root if self.parsed else "")
        if not proj or not Path(proj).is_dir():
            self.warn("提示", "请先解析 .uvprojx 或选择目标 CMakeLists.txt。")
            return
        info = self.parsed

        def _done(rep: KeilGccCompatReport) -> None:
            lines = [
                f"=== Keil → GCC 兼容性体检 ({proj}) ===",
                rep.summary,
                f"手写 stdint={'是' if rep.has_manual_stdint else '否'} | Keil 关键字={'是' if rep.has_packed_usage else '否'} | "
                f"需要 CMSIS-DSP={'是' if rep.needs_cmsis_dsp else '否'} | 已链接 GCC DSP 库={'是' if rep.has_gcc_dsp_lib else '否'}",
                "",
            ]
            for it in rep.issues:
                loc = f"{it.file_rel}:{it.line_no}" if it.line_no else it.file_rel
                lines += [f"[{it.severity.upper()}] {loc} — {it.detail}", f"    建议：{it.suggestion}"]
            self.txt.setPlainText("\n".join(lines))
            self.log(f"Keil→GCC 兼容体检完成：{rep.summary}")

        self.run_task("compat", "Keil → GCC 兼容体检", lambda c: scan_keil_gcc_compatibility(proj, uvprojx_info=info, cancel=c.cancel), _done, [self.btn_compat])

    def _build_dsp(self) -> None:
        cm = self.ed_cmake.text().strip()
        if not cm or not Path(cm).is_file():
            self.warn("提示", "请先选择目标 CubeMX 的 CMakeLists.txt。")
            return
        gcc_bin = self.state.paths.arm_bin
        if not gcc_bin or not (Path(gcc_bin) / "arm-none-eabi-gcc.exe").is_file():
            self.warn("提示", "未定位到 arm-none-eabi-gcc bin 目录，请在「VS Code 设置」页填写。")
            return
        proj = str(Path(cm).parent)
        mcpu = self._core_override() or (self.parsed.mcpu if self.parsed else "")
        packs = self.state.env_report.keil.packs_dir if self.state.env_report else ""
        if not self.ask(
            "确认编译并链接 CMSIS-DSP",
            f"将用本机 ARM.CMSIS-DSP 源码编译静态库到 {proj}\\lib\\，并在 CMakeLists.txt 的 target_link_libraries 中追加该库（写入前自动备份）。继续？",
        ):
            return
        mgr = self.backup_mgr

        def _done(res: dict) -> None:
            self.files_changed()
            msg = (
                f"已基于 CMSIS-DSP {res['dsp_version']} 编译：\n- 输出：{res['lib_path']}（{res['size_bytes'] / 1024.0:.1f} KB）\n"
                f"- 编译参数：{' '.join(res['gcc_flags'])}\n- 分组源文件：{len(res['compiled_sources'])} 个（已包含 FFT / 矩阵 / 滤波等全部函数）\n"
                f"- CMakeLists.txt：{'已追加 target_link_libraries' if res['cmake_linked'] else '已存在，跳过'}"
            )
            self.log(f"CMSIS-DSP 静态库生成完成：{res['lib_rel']}")
            self.info("CMSIS-DSP 编译完成", msg)

        self.run_task(
            "dsp",
            "编译本地 CMSIS-DSP 静态库",
            lambda c: build_cmsis_dsp_gcc_static_lib(proj, gcc_bin, mcpu=mcpu, packs_dir=packs, link_to_cmake=True, backup_mgr=mgr, log_cb=c.log, cancel=c.cancel),
            _done,
            [self.btn_dsp],
        )


__all__ = ["KeilTab"]
