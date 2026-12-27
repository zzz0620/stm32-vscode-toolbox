"""导航页「VS Code 插件」：插件冲突 / 冗余 / 孤儿目录清理与核心全家桶安装。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QTableWidgetItem, QVBoxLayout

from core.extensions import (
    RECOMMENDED_BUNDLE,
    ExtensionItem,
    clean_orphan_dirs,
    compute_extensions_summary,
    install_extensions,
    scan_extensions,
    uninstall_extensions,
)
from ui.common import AppContext, BasePage, button_row, hint_label, make_table, set_status_item, title_label

CAT_LABELS = {"recommended": "推荐保留", "conflict": "与 clangd 冲突", "redundant": "重复冗余", "orphan": "孤儿目录", "normal": "常规"}


class ExtensionsPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)
        layout.addWidget(title_label("VS Code 插件管理"))

        self.lbl_summary = QLabel("点击「刷新插件与孤儿目录」查看全家桶就绪率、冲突数及残留体积。")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet("background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; padding: 6px 10px;")
        layout.addWidget(self.lbl_summary)
        layout.addWidget(
            hint_label(
                "卸载与 clangd 冲突的 C/C++ 插件（cpptools）可消除跳转抢占与假红线；"
                "孤儿目录指默认配置与全部 Profiles 都未登记的残留文件夹，删除前会再次核对。"
            )
        )

        self.btn_scan = QPushButton("刷新插件与孤儿目录")
        self.btn_scan.clicked.connect(self.scan)
        self.btn_sel = QPushButton("勾选全部冲突与冗余")
        self.btn_sel.clicked.connect(self._select_conflicts)
        self.btn_uninstall = QPushButton("卸载已勾选插件")
        self.btn_uninstall.setObjectName("DangerBtn")
        self.btn_uninstall.clicked.connect(self._uninstall)
        self.btn_clean = QPushButton("清理孤儿目录")
        self.btn_clean.setObjectName("DangerBtn")
        self.btn_clean.clicked.connect(self._clean_orphans)
        self.btn_bundle = QPushButton("安装核心全家桶")
        self.btn_bundle.setToolTip("CMake Tools + clangd + Cortex-Debug + CMake 语法 + ARM 汇编")
        self.btn_bundle.setObjectName("PrimaryBtn")
        self.btn_bundle.clicked.connect(self._install_bundle)
        layout.addWidget(button_row(self.btn_scan, self.btn_sel, self.btn_uninstall, self.btn_clean, self.btn_bundle))

        self.tbl = make_table(["选择", "插件 ID / 目录名", "版本", "分类", "嵌入式规则说明"], stretch_cols=(1, 4))
        layout.addWidget(self.tbl, stretch=1)
        self._modify_widgets = [self.btn_scan, self.btn_uninstall, self.btn_clean, self.btn_bundle]

    def _paths(self) -> tuple[str, str]:
        vc = self.state.vscode()
        return vc.code_cmd, vc.extensions_dir

    def scan(self) -> None:
        code_cmd, ext_dir = self._paths()
        if not code_cmd:
            self.warn("提示", "未检测到 VS Code (code.cmd)，请先在体检页确认安装路径。")
            return

        def _done(payload) -> None:
            items, s = payload
            self.state.ext_items = items
            self.state.ext_summary = s
            self.state.ext_items_changed.emit()
            self._render(items)
            missing = s["missing_bundle"]
            miss_txt = f"（还缺：{', '.join(missing)}）" if missing else "（核心全家桶已齐全）"
            self.lbl_summary.setText(
                f"全家桶 {s['bundle_installed']}/{s['bundle_total']}{miss_txt}  |  与 clangd 冲突：{s['conflict_count']} 个  |  "
                f"重复冗余：{s['redundant_count']} 个  |  孤儿残留：{s['orphan_count']} 个（约 {s['orphan_mb']} MB）"
            )

        def _task(c):
            items = scan_extensions(code_cmd, ext_dir, cancel=c.cancel)
            # 统计孤儿目录体积要遍历整个目录树，必须在后台算好再交给界面
            return items, compute_extensions_summary(items)

        self.run_task("ext", "扫描 VS Code 插件与孤儿目录", _task, _done, self._modify_widgets)

    def _render(self, items: list[ExtensionItem]) -> None:
        self.tbl.setRowCount(len(items))
        for row, item in enumerate(items):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.tbl.setItem(row, 0, chk)
            self.tbl.setItem(row, 1, QTableWidgetItem(item.ext_id))
            self.tbl.setItem(row, 2, QTableWidgetItem(item.version))
            cat = QTableWidgetItem(CAT_LABELS.get(item.category, item.category))
            set_status_item(cat, item.category)
            self.tbl.setItem(row, 3, cat)
            self.tbl.setItem(row, 4, QTableWidgetItem(item.note))

    def _select_conflicts(self) -> None:
        for row, item in enumerate(self.state.ext_items):
            cell = self.tbl.item(row, 0)
            if cell is not None and item.category in ("conflict", "redundant"):
                cell.setCheckState(Qt.CheckState.Checked)

    def _report(self, title: str, results) -> None:
        if isinstance(results, dict):
            fails = [f"{k}: {msg}" for k, (ok, msg) in results.items() if not ok]
            total = len(results)
        else:
            fails = [f"{Path(p).name}: {msg}" for p, ok, msg in results if not ok]
            total = len(results)
        if fails:
            self.warn(title, f"共 {total} 项，其中 {len(fails)} 项未完成：\n" + "\n".join(fails[:15]))
        else:
            self.info(title, f"全部 {total} 项已完成。")
        self.scan()

    def _uninstall(self) -> None:
        code_cmd, _ = self._paths()
        targets = [
            item.ext_id
            for row, item in enumerate(self.state.ext_items)
            if (cell := self.tbl.item(row, 0)) and cell.checkState() == Qt.CheckState.Checked and item.category != "orphan"
        ]
        if not code_cmd or not targets:
            self.info("提示", "请先勾选要卸载的已激活插件（孤儿目录请用「清理孤儿目录」）。")
            return
        if not self.ask("确认卸载", f"确定卸载以下 {len(targets)} 个插件？\n" + "\n".join(targets), danger=True):
            return
        self.run_task(
            "ext",
            f"批量卸载 {len(targets)} 个插件",
            lambda c: uninstall_extensions(code_cmd, targets, log_cb=c.log, cancel=c.cancel),
            lambda r: self._report("卸载结果", r),
            self._modify_widgets,
        )

    def _clean_orphans(self) -> None:
        _, ext_dir = self._paths()
        orphans = [i.location for i in self.state.ext_items if i.category == "orphan" and i.location]
        if not orphans:
            self.info("提示", "当前未发现孤儿插件目录（可先点击刷新扫描）。")
            return
        preview = "\n".join(Path(p).name for p in orphans[:10])
        if len(orphans) > 10:
            preview += f"\n... 及另外 {len(orphans) - 10} 个目录"
        if not self.ask("确认清理孤儿目录", f"将永久删除 {len(orphans)} 个未被任何配置登记的目录（删除前会再次核对）：\n{preview}", danger=True):
            return
        self.run_task(
            "ext",
            "清理孤儿插件目录",
            lambda c: clean_orphan_dirs(ext_dir, orphans, log_cb=c.log, cancel=c.cancel),
            lambda r: self._report("清理结果", r),
            self._modify_widgets,
        )

    def _install_bundle(self) -> None:
        code_cmd, _ = self._paths()
        if not code_cmd:
            self.warn("提示", "未检测到 VS Code (code.cmd)。")
            return
        ids = [i for i, _ in RECOMMENDED_BUNDLE]
        self.run_task(
            "ext",
            "安装核心插件全家桶",
            lambda c: install_extensions(code_cmd, ids, log_cb=c.log, cancel=c.cancel),
            lambda r: self._report("安装结果", r),
            self._modify_widgets,
        )


__all__ = ["ExtensionsPage"]
