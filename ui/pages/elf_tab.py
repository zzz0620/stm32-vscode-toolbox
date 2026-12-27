"""「烧录与调试」子页：Flash/RAM 占用分析与 STM32H7 审计。"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.elf_audit import (
    ElfMemoryReport,
    analyze_elf_dma_risks,
    analyze_elf_memory_usage,
    inspect_h7_linker_script,
    patch_h7_linker_script,
    resolve_binutils_for_elf,
)
from ui.common import AppContext, BasePage, button_row, group, hint_label, make_table, set_status_item


class ElfTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        self._report: Optional[ElfMemoryReport] = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        ld_box = group("1. STM32H7 链接脚本 (.ld) .ram_d2 段体检与修补")
        lg = QGridLayout(ld_box)
        lg.addWidget(
            hint_label(
                "STM32H7 默认把变量放在 DTCMRAM (0x2000xxxx)，DMA1/DMA2 硬件上访问不到 DTCMRAM；"
                "补入 .ram_d2 后给 DMA 缓冲加 __attribute__((section(\".ram_d2\"))) 即可。"
            ),
            0,
            0,
            1,
            3,
        )
        self.ed_ld = QLineEdit()
        self.ed_ld.setPlaceholderText("选择 STM32H7xx_FLASH.ld")
        btn_ld = QPushButton("选择 .ld...")
        btn_ld.clicked.connect(self._browse_ld)
        btn_check = QPushButton("体检 .ld")
        btn_check.clicked.connect(self._check_ld)
        self.btn_patch = QPushButton("一键补入 .ram_d2 段")
        self.btn_patch.setObjectName("PrimaryBtn")
        self.btn_patch.clicked.connect(self._patch_ld)
        self.lbl_ld = QLabel("尚未体检")
        self.lbl_ld.setWordWrap(True)
        lg.addWidget(QLabel("链接脚本："), 1, 0)
        lg.addWidget(self.ed_ld, 1, 1)
        lg.addWidget(btn_ld, 1, 2)
        lg.addWidget(button_row(btn_check, self.btn_patch), 2, 0, 1, 3)
        lg.addWidget(self.lbl_ld, 3, 0, 1, 3)
        lg.setColumnStretch(1, 1)
        layout.addWidget(ld_box)

        elf_box = group("2. ELF 内存占用（Flash / RAM 进度 + Top 25 大符号 + H7 DMA 审计，兼容 ARM & RISC-V）")
        el = QVBoxLayout(elf_box)
        row = QHBoxLayout()
        self.ed_elf = QLineEdit()
        self.ed_elf.setPlaceholderText("选择 build/Debug/*.elf 或 HPM build/output/*.elf")
        btn_elf = QPushButton("选择 .elf...")
        btn_elf.clicked.connect(self._browse_elf)
        row.addWidget(QLabel("ELF 文件："))
        row.addWidget(self.ed_elf, stretch=1)
        row.addWidget(btn_elf)
        el.addLayout(row)
        self.btn_audit = QPushButton("分析内存占用与 DMA 风险")
        self.btn_audit.setObjectName("PrimaryBtn")
        self.btn_audit.clicked.connect(self._audit)
        self.cb_filter = QComboBox()
        self.cb_filter.addItems(["全部符号", "仅 RAM (BSS/DATA)", "仅 FLASH (代码/只读)"])
        self.cb_filter.currentIndexChanged.connect(self._render_top)
        btn_export = QPushButton("导出内存报告 (.md)")
        btn_export.clicked.connect(self._export)
        el.addWidget(button_row(self.btn_audit, self.cb_filter, btn_export))
        self.lbl_summary = QLabel("等待选择 .elf 并解析（自动识别同目录 *_FLASH.ld 容量上限）。")
        self.lbl_summary.setWordWrap(True)
        el.addWidget(self.lbl_summary)
        self.bars = QWidget()
        self.bars_layout = QGridLayout(self.bars)
        self.bars_layout.setContentsMargins(0, 2, 0, 2)
        el.addWidget(self.bars)
        self.tbl_top = make_table(["Top 25 符号", "类型", "归属区 / 地址", "大小"], stretch_cols=(0,), min_height=240)
        el.addWidget(self.tbl_top)
        self.tbl_risk = make_table(["H7 风险", "符号名", "地址", "大小(B)", "区域与说明"], stretch_cols=(4,), min_height=200)
        el.addWidget(self.tbl_risk)
        layout.addWidget(elf_box)

    # ------------------------------------------------------------------
    def _browse_ld(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 STM32H7 链接脚本", self.dialog_dir(self.ed_ld.text().strip()), "Linker Script (*.ld)")
        if chosen:
            self.ed_ld.setText(chosen)
            self._check_ld()

    def _check_ld(self) -> None:
        ld = self.ed_ld.text().strip()
        if not ld:
            return
        res = inspect_h7_linker_script(ld)
        color = "#1A7F37" if res.has_ram_d2_section else ("#CF222E" if res.is_h7 else "#57606A")
        self.lbl_ld.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.lbl_ld.setText(res.message)
        self.log(f"H7 .ld 体检：{res.message}")

    def _patch_ld(self) -> None:
        ld = self.ed_ld.text().strip()
        if not ld:
            return
        chk = inspect_h7_linker_script(ld)
        if not chk.is_h7 or chk.has_ram_d2_section or not chk.has_ram_d2_memory:
            self._check_ld()
            self.info("无需修补", chk.message)
            return
        if not self.ask("确认修改链接脚本", f"将向 {Path(ld).name} 的 SECTIONS 块补入 .ram_d2 段（写入前自动备份）。继续？"):
            return
        try:
            ok, msg = patch_h7_linker_script(ld, backup_mgr=self.backup_mgr)
        except Exception as exc:
            self.warn("修补失败", f"{type(exc).__name__}: {exc}")
            return
        self.files_changed()
        self.log(f"H7 .ld 修补：{msg}")
        self._check_ld()
        (self.info if ok else self.warn)("修补结果", msg)

    def _browse_elf(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择 ELF 文件", self.dialog_dir(self.ed_elf.text().strip()), "ELF (*.elf);;All (*.*)")
        if chosen:
            self.ed_elf.setText(chosen)

    def _audit(self) -> None:
        elf = self.ed_elf.text().strip()
        if not elf or not Path(elf).is_file():
            self.info("提示", "请先选择一个存在的 .elf 文件。")
            return
        sdk_nm = [(s.nm_exe, s.size_exe) for s in ([self.state.current_hpm_sdk()] if self.state.current_hpm_sdk() else []) + self.state.hpm_sdks]
        try:
            nm, size, arch = resolve_binutils_for_elf(elf, self.state.arm_bin_dirs(), sdk_nm)
        except (OSError, ValueError) as exc:
            self.warn("无法分析", str(exc))
            return
        ld_hint = self.ed_ld.text().strip()

        def _task(c):
            rep = analyze_elf_memory_usage(elf, nm, size, ld_hint, cancel=c.cancel)
            dma = analyze_elf_dma_risks(elf, nm, cancel=c.cancel) if rep.is_h7_layout else None
            return rep, dma

        def _done(payload) -> None:
            rep, dma = payload
            self._report = rep
            self._render_bars(rep)
            self._render_top()
            if dma is not None:
                self.lbl_summary.setText(f"{rep.summary}\n{dma.summary}\n{dma.advice}")
                rows = dma.dtcm_risks + dma.ram_d2_buffers
                self.tbl_risk.setRowCount(len(rows))
                for r, s in enumerate(rows):
                    lv = QTableWidgetItem(s.risk_level)
                    set_status_item(lv, s.risk_level)
                    for col, it in enumerate((lv, QTableWidgetItem(s.name), QTableWidgetItem(f"0x{s.address:08X}"), QTableWidgetItem(str(s.size)), QTableWidgetItem(f"[{s.region}] {s.reason}"))):
                        self.tbl_risk.setItem(r, col, it)
            else:
                why = "RISC-V 固件" if rep.arch == "RISC-V" else "链接脚本中没有 DTCMRAM / RAM_D2（非 STM32H7）"
                self.lbl_summary.setText(f"{rep.summary}\n（{why}，已跳过 H7 DTCMRAM DMA 审计）")
                self.tbl_risk.setRowCount(0)
            self.log(f"ELF 内存与符号审计完成：{rep.summary}")

        self.run_task("elf", f"解析 {arch} ELF 内存占用与符号表", _task, _done, [self.btn_audit])

    def _render_bars(self, rep: ElfMemoryReport) -> None:
        while self.bars_layout.count():
            item = self.bars_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for idx, reg in enumerate(rep.regions[:8]):
            lbl = QLabel(f"{reg.name} ({reg.used / 1024.0:.1f} / {reg.length / 1024.0:.0f} KB)")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(round(reg.pct)))
            bar.setFormat(f"{reg.pct:.1f}%")
            color = "#CF222E" if reg.pct >= 90 else ("#BF8700" if reg.pct >= 80 else "#1A7F37")
            bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {color}; }}")
            self.bars_layout.addWidget(lbl, idx, 0)
            self.bars_layout.addWidget(bar, idx, 1)
        self.bars_layout.setColumnStretch(1, 1)

    def _render_top(self) -> None:
        rep = self._report
        if rep is None:
            return
        mode = self.cb_filter.currentIndex()
        syms = rep.top_symbols
        if mode == 1:
            syms = [s for s in syms if "RODATA" not in s.kind.upper() and "FLASH" not in s.region.upper() and (any(k in s.kind.upper() for k in ("BSS", "(DATA)", "COMMON", "RAM")) or "RAM" in s.region.upper())]
        elif mode == 2:
            syms = [s for s in syms if any(k in s.kind.upper() for k in ("RODATA", "TEXT", "WEAK")) or "FLASH" in s.region.upper()]
        self.tbl_top.setRowCount(len(syms))
        for i, s in enumerate(syms):
            size = f"{s.size / 1024.0:.2f} KB" if s.size >= 1024 else f"{s.size} B"
            for col, val in enumerate((s.name, s.kind, f"{s.region} @ 0x{s.address:08X}", size)):
                self.tbl_top.setItem(i, col, QTableWidgetItem(val))

    def _export(self) -> None:
        rep = self._report
        if rep is None:
            self.info("提示", "请先分析一个 .elf 文件。")
            return
        default = Path(rep.elf_path).with_name(f"elf_memory_{Path(rep.elf_path).stem}.md")
        dest, _ = QFileDialog.getSaveFileName(self, "导出 ELF 内存占用报告", str(default), "Markdown (*.md)")
        if not dest:
            return
        lines = [f"# ELF 内存占用报告 — `{Path(rep.elf_path).name}`", "", f"- 架构：`{rep.arch}`", f"- 汇总：{rep.summary}", ""]
        if rep.regions:
            lines += ["## 存储区占用", "| 区域 | 已用 | 总量 | 占比 |", "|---|---|---|---|"]
            lines += [f"| {r.name} | {r.used} B | {r.length} B | {r.pct:.1f}% |" for r in rep.regions]
            lines.append("")
        lines += ["## Top 符号占用排行", "| 排名 | 符号名 | 类型 | 区域 / 地址 | 大小 |", "|---|---|---|---|---|"]
        for i, s in enumerate(rep.top_symbols, start=1):
            size = f"{s.size / 1024.0:.2f} KB" if s.size >= 1024 else f"{s.size} B"
            lines.append(f"| {i} | `{s.name}` | {s.kind} | {s.region} `0x{s.address:08X}` | {size} |")
        try:
            Path(dest).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            self.warn("导出失败", str(exc))
            return
        self.log(f"已导出 ELF 内存报告：{dest}")
        self.info("导出成功", f"已保存至：\n{dest}")


__all__ = ["ElfTab"]
