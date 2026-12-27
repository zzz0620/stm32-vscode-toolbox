"""导航页「环境体检」：工具链与 PATH 冲突、USB 下载器与串口、新人验收单（只读）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.env_scanner import (
    EnvironmentReport,
    compute_readiness_summary,
    generate_newcomer_acceptance_report,
    scan_environment,
)
from core.downloader import USER_PATH_SAFE_LIMIT
from ui.common import AppContext, BasePage, MONO_STYLE, group, hint_label, make_table, set_status_item, title_label, wrap_scroll


class EnvPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        outer.addWidget(wrap_scroll(body))
        layout = QVBoxLayout(body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(title_label("环境与硬件体检"), stretch=1)
        self.btn_acceptance = QPushButton("生成新人验收单")
        self.btn_acceptance.clicked.connect(self._open_acceptance_dialog)
        self.btn_rescan = QPushButton("重新全面体检")
        self.btn_rescan.setObjectName("PrimaryBtn")
        self.btn_rescan.clicked.connect(self.run_env_scan)
        header.addWidget(self.btn_acceptance)
        header.addWidget(self.btn_rescan)
        layout.addLayout(header)

        cards = QGridLayout()
        cards.setSpacing(8)
        self._cards: list[tuple[QFrame, QLabel, QLabel]] = []
        for idx, name in enumerate(("编译链", "代码补全", "OpenOCD", "IDE 环境", "硬件下载器")):
            card = QFrame()
            card.setStyleSheet("QFrame { background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; }")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(8, 6, 8, 6)
            c_lay.setSpacing(2)
            k = QLabel(name)
            k.setStyleSheet("font-weight: 600; color: #24292F; border: none; background: transparent;")
            v = QLabel("体检中...")
            v.setWordWrap(True)
            v.setStyleSheet("font-size: 8.5pt; color: #57606A; border: none; background: transparent;")
            c_lay.addWidget(k)
            c_lay.addWidget(v)
            cards.addWidget(card, idx // 3, idx % 3)
            self._cards.append((card, k, v))
        layout.addLayout(cards)

        summary_box = group("系统环境摘要（只读检测）")
        form = QFormLayout(summary_box)
        self.lbl = {}
        for key, title in (
            ("vscode", "VS Code："),
            ("settings", "配置路径："),
            ("keil", "Keil 实例："),
            ("cubemx", "CubeMX："),
            ("hpm", "先楫 HPM："),
            ("proxy", "系统代理："),
            ("path", "User PATH："),
        ):
            lbl = QLabel("待扫描")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(title, lbl)
            self.lbl[key] = lbl
        layout.addWidget(summary_box)

        tools_box = group("核心工具链与 PATH 冲突检测")
        tl = QVBoxLayout(tools_box)
        self.tbl_tools = make_table(["工具", "状态", "版本", "当前命中路径", "诊断与冲突说明"], stretch_cols=(3, 4), min_height=200)
        tl.addWidget(self.tbl_tools)
        layout.addWidget(tools_box)

        hw_box = group("已接入 USB 下载器与串口 (COMx)")
        hl = QVBoxLayout(hw_box)
        self.tbl_hw = make_table(["类型", "设备名称", "端口 / 推荐配置"], stretch_cols=(1,), min_height=120)
        hl.addWidget(self.tbl_hw)
        layout.addWidget(hw_box)

        layout.addWidget(hint_label("OpenOCD 连接测试（只读，不擦写 Flash）在「烧录与调试」页。"))
        layout.addStretch()

    # ------------------------------------------------------------------
    def run_env_scan(self) -> None:
        def _done(report: EnvironmentReport) -> None:
            self.state.set_env_report(report)
            self._render(report)

        def _err(exc: BaseException, _trace: str) -> None:
            for _card, _k, v in self._cards:
                v.setText("体检失败，见日志")
            self.warn("体检失败", f"{type(exc).__name__}: {exc}")

        if self.run_task("env_scan", "环境与硬件体检", lambda c: scan_environment(cancel=c.cancel), _done, [self.btn_rescan], _err):
            # 让用户看到确实在重新检测，而不是旧结果原样不动
            for card, k, v in self._cards:
                card.setStyleSheet("QFrame { background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; }")
                k.setStyleSheet("font-weight: 600; color: #24292F; border: none; background: transparent;")
                k.setText(k.text().split("] ", 1)[-1])
                v.setText("体检中...")

    def _render(self, report: EnvironmentReport) -> None:
        styles = {
            "ok": ("#1A7F37", "#F0FFF4", "#B7E4C7", "[就绪] "),
            "warn": ("#9A6700", "#FFFBEB", "#F3D9A4", "[注意] "),
            "err": ("#CF222E", "#FFF5F5", "#F5B7B1", "[缺失] "),
        }
        for idx, (name, st, detail) in enumerate(compute_readiness_summary(report)):
            if idx >= len(self._cards):
                break
            card, k, v = self._cards[idx]
            fg, bg, border, prefix = styles.get(st, ("#24292F", "#F6F8FA", "#D0D7DE", ""))
            card.setStyleSheet(f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 4px; }}")
            k.setStyleSheet(f"font-weight: 600; color: {fg}; border: none; background: transparent;")
            k.setText(prefix + name)
            v.setText(detail)

        vc = report.vscode
        self.lbl["vscode"].setText(f"已安装：{vc.code_cmd}" if vc.found else "未检测到 code.cmd")
        self.lbl["settings"].setText(f"settings.json: {vc.settings_json}\nkeybindings.json: {vc.keybindings_json}")
        self.lbl["keil"].setText(report.keil.note)
        self.lbl["cubemx"].setText(report.cubemx.note)
        self.lbl["hpm"].setText(
            f"探测到 {len(report.hpm_sdks)} 套 sdk_env：" + " | ".join(s.display_label for s in report.hpm_sdks)
            if report.hpm_sdks
            else "未检测到先楫 HPM sdk_env（如需开发 HPM6750 等 RISC-V，可在「工具链与离线包」页下载）"
        )
        self.lbl["proxy"].setText(
            f"已启用（只读检测）：{report.proxy.url}" if report.proxy.enabled and report.proxy.url else "未启用系统代理（直连；已校验哈希的文件会自动走国内镜像）"
        )
        if report.user_path_error:
            self.lbl["path"].setStyleSheet("color: #CF222E; font-weight: 600;")
            self.lbl["path"].setText(report.user_path_error + "（为安全起见已禁用 User PATH 写入）")
        else:
            n, length = len(report.user_path_entries), report.user_path_length
            warn = length >= USER_PATH_SAFE_LIMIT - 300
            self.lbl["path"].setStyleSheet("color: #9A6700; font-weight: 600;" if warn else "color: #24292F;")
            tail = f"（接近 {USER_PATH_SAFE_LIMIT} 字符安全上限，建议清理无效条目）" if warn else "（正常）"
            self.lbl["path"].setText(f"共 {n} 条 / {length} 字符{tail}")

        st_text = {"ok": "正常", "warning": "警告", "conflict": "冲突/异常", "missing": "缺失"}
        self.tbl_tools.setRowCount(len(report.tools))
        for row, tool in enumerate(report.tools):
            it_status = QTableWidgetItem(st_text.get(tool.status, tool.status))
            set_status_item(it_status, tool.status)
            notes = list(tool.issues)
            set_cand = tool.settings_candidate()
            if notes and set_cand is not None and set_cand.status == "ok":
                notes.append(f"VS Code 已指定 {set_cand.path}，插件与工具箱任务使用它，以上问题只影响命令行")
            if not notes and tool.candidates:
                active = next((c for c in tool.candidates if c.active), tool.candidates[0])
                notes.append(active.note or f"来源：{active.source}")
            it_note = QTableWidgetItem("；".join(notes))
            if tool.status in ("conflict", "missing"):
                it_note.setForeground(QColor("#CF222E"))
            for col, it in enumerate(
                (QTableWidgetItem(tool.name), it_status, QTableWidgetItem(tool.version or "-"), QTableWidgetItem(tool.active_path or "未命中"), it_note)
            ):
                self.tbl_tools.setItem(row, col, it)

        rows = report.probes + report.com_ports
        self.tbl_hw.setRowCount(len(rows))
        for row, dev in enumerate(rows):
            self.tbl_hw.setItem(row, 0, QTableWidgetItem(dev.kind))
            self.tbl_hw.setItem(row, 1, QTableWidgetItem(dev.name))
            self.tbl_hw.setItem(row, 2, QTableWidgetItem(dev.port or dev.recommended_interface))

    def _open_acceptance_dialog(self) -> None:
        report = self.state.env_report
        if report is None:
            self.info("提示", "请先等待本机环境体检完成，再导出新人验收单。")
            return
        ext_summary = self.state.ext_summary

        dlg = QDialog(self)
        dlg.setWindowTitle("战队新人开发环境一键验收单")
        dlg.resize(780, 560)
        lay = QVBoxLayout(dlg)
        top = QHBoxLayout()
        ed_member = QLineEdit()
        ed_member.setPlaceholderText("可选：填写姓名/学号或工位备注")
        top.addWidget(QLabel("成员备注："))
        top.addWidget(ed_member, stretch=1)
        lay.addLayout(top)
        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setStyleSheet(MONO_STYLE)
        lay.addWidget(txt, stretch=1)

        def _regen() -> None:
            txt.setPlainText(
                generate_newcomer_acceptance_report(report, ext_summary, self.state.last_handshake, ed_member.text().strip())
            )

        ed_member.textChanged.connect(lambda _s: _regen())
        _regen()

        btn_copy = QPushButton("复制到剪贴板")
        btn_copy.setObjectName("PrimaryBtn")
        btn_save = QPushButton("导出为 Markdown (.md)...")
        btn_close = QPushButton("关闭")

        def _copy() -> None:
            QApplication.clipboard().setText(txt.toPlainText())
            self.log("已复制新人环境验收单到剪贴板。")
            self.info("已复制", "验收单已复制到剪贴板。")

        def _save() -> None:
            default = self.documents_dir() / f"env_acceptance_{datetime.now().strftime('%Y%m%d_%H%M')}.md"
            dest, _ = QFileDialog.getSaveFileName(dlg, "保存新人环境验收单", str(default), "Markdown (*.md);;Text (*.txt)")
            if not dest:
                return
            try:
                Path(dest).write_text(txt.toPlainText(), encoding="utf-8")
            except OSError as exc:
                self.warn("导出失败", str(exc))
                return
            self.log(f"已导出新人验收单：{dest}")
            self.info("导出成功", f"已保存至：\n{dest}")

        btn_copy.clicked.connect(_copy)
        btn_save.clicked.connect(_save)
        btn_close.clicked.connect(dlg.accept)
        row = QHBoxLayout()
        row.addWidget(btn_copy)
        row.addWidget(btn_save)
        row.addStretch()
        row.addWidget(btn_close)
        lay.addLayout(row)
        dlg.exec()


__all__ = ["EnvPage"]
