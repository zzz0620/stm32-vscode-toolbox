"""引脚表控件：按外设分组，每个信号一个下拉框（只列出该芯片能接的引脚），实时标出冲突。"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.hpm_pintable import GROUP_TITLES, PinIssue, PinTable, check_selection, selection_differs, split_signal

UNUSED = "（不使用）"
# 默认显示的信号；其余信号勾选「显示全部信号」后出现
MAIN_SIGNALS = {
    "CAN": ["TXD", "RXD"],
    "MCAN": ["TXD", "RXD"],
    "UART": ["TXD", "RXD"],
    "SPI": ["SCLK", "MOSI", "MISO", "CSN", "CS_0"],
    "I2C": ["SCL", "SDA"],
    "USB": ["ID", "OC", "PWR"],
    "PWM": ["P_0"],
    "GPTMR": ["COMP_0"],
}
_RED, _ORANGE, _GREY, _BLUE = QColor("#CF222E"), QColor("#9A6700"), QColor("#57606A"), QColor("#0969DA")


class PinTableWidget(QWidget):
    changed = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._table: Optional[PinTable] = None
        self._sel: dict[tuple[str, str], str] = {}
        self._instances: list[str] = []
        self._combos: dict[tuple[str, str], QComboBox] = {}
        self._parents: dict[str, QTreeWidgetItem] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["外设 / 信号", "引脚", "说明"])
        self.tree.setMinimumHeight(320)
        self.tree.setColumnWidth(0, 150)
        self.tree.setColumnWidth(1, 220)
        self.tree.setUniformRowHeights(True)
        self.tree.setStyleSheet("QTreeWidget::item { min-height: 26px; }")
        lay.addWidget(self.tree)
        row = QHBoxLayout()
        self.cb_add = QComboBox()
        self.cb_add.setMinimumWidth(160)
        self.cb_add.activated.connect(self._on_add)
        self.btn_remove = QPushButton("移除选中外设")
        self.btn_remove.clicked.connect(self._on_remove)
        self.chk_all = QCheckBox("显示全部信号")
        self.chk_all.toggled.connect(lambda _v: self._rebuild())
        self.btn_reset = QPushButton("恢复为板卡方案")
        self.btn_reset.clicked.connect(self.reset)
        btn_expand = QPushButton("全部展开")
        btn_expand.clicked.connect(self.tree.expandAll)
        for w in (self.cb_add, self.btn_remove, self.chk_all, btn_expand, self.btn_reset):
            row.addWidget(w)
        row.addStretch()
        lay.addLayout(row)
        self.lbl_summary = QLabel("")
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

    # ------------------------------------------------------------------
    def set_table(self, table: Optional[PinTable]) -> None:
        self._table = table
        self.reset()

    def table(self) -> Optional[PinTable]:
        return self._table

    def reset(self) -> None:
        t = self._table
        self._sel = dict(t.assigned) if t else {}
        self._instances = t.instances_in_use() if t else []
        self._rebuild()
        self.changed.emit()

    def selection(self) -> dict[tuple[str, str], str]:
        return dict(self._sel)

    def is_modified(self) -> bool:
        return self._table is not None and selection_differs(self._table, self._sel)

    def issues(self) -> list[PinIssue]:
        return check_selection(self._table, self._sel) if self._table else []

    def load_selection(self, sel: dict[tuple[str, str], str]) -> list[str]:
        """载入外部引脚分配（例如从 .hpmpc 读入）；返回无法使用的条目。"""
        t = self._table
        if t is None:
            return []
        skipped: list[str] = []
        new: dict[tuple[str, str], str] = {k: "" for k, v in self._sel.items() if v}
        for (inst, sig), pad in sel.items():
            if pad in t.options.get(inst, {}).get(sig, []):
                new[(inst, sig)] = pad
            else:
                skipped.append(f"{inst}.{sig} = {pad}")
        self._sel = new
        used = {i for (i, _s), p in new.items() if p}
        self._instances = sorted(set(self._instances) | used, key=lambda x: list(t.options).index(x) if x in t.options else 999)
        self._rebuild()
        self.changed.emit()
        return skipped

    # ------------------------------------------------------------------
    def _signals_for(self, inst: str) -> list[str]:
        t = self._table
        sigs = list(t.options.get(inst, {})) if t else []
        if self.chk_all.isChecked():
            return sigs
        grp = split_signal(f"{inst}_X")
        main = MAIN_SIGNALS.get(grp[0], []) if grp else []
        used = {s for (i, s), p in self._sel.items() if i == inst and (p or (i, s) in (t.assigned if t else {}))}
        show = [s for s in sigs if s in used or s in main]
        # SPI 片选两种写法（CSN / CS_0）只显示芯片实际有的那种
        return show or sigs[:2]

    def _rebuild(self) -> None:
        t = self._table
        expanded = {i for i, it in self._parents.items() if it.isExpanded()}
        self.tree.clear()
        self._combos.clear()
        self._parents.clear()
        if t is None:
            self.cb_add.clear()
            self.lbl_summary.setText("选择板卡后显示引脚表")
            return
        for inst in self._instances:
            if inst not in t.options:
                continue
            parent = QTreeWidgetItem([inst, "", ""])
            f = parent.font(0)
            f.setBold(True)
            parent.setFont(0, f)
            self.tree.addTopLevelItem(parent)
            self._parents[inst] = parent
            for sig in self._signals_for(inst):
                child = QTreeWidgetItem([sig, "", ""])
                parent.addChild(child)
                cb = QComboBox()
                cb.setMinimumHeight(24)
                cb.addItem(UNUSED, "")
                for pad in t.options[inst][sig]:
                    alias = t.alias_for(inst, pad)
                    other = t.other_use.get(pad)
                    label = pad + (f"  {alias}" if alias else "") + (f"  [已被 {other} 使用]" if other else "")
                    cb.addItem(label, pad)
                cur = self._sel.get((inst, sig), "")
                idx = cb.findData(cur)
                cb.setCurrentIndex(idx if idx >= 0 else 0)
                cb.currentIndexChanged.connect(lambda _i, k=(inst, sig), c=cb: self._on_pick(k, c))
                self.tree.setItemWidget(child, 1, cb)
                self._combos[(inst, sig)] = cb
            parent.setExpanded(inst in expanded)
        self._refresh_add_combo()
        self._refresh_status()

    def _refresh_add_combo(self) -> None:
        t = self._table
        self.cb_add.blockSignals(True)
        self.cb_add.clear()
        self.cb_add.addItem("＋ 添加外设…", "")
        if t is not None:
            for inst in t.options:
                if inst not in self._instances:
                    grp = split_signal(f"{inst}_X")
                    title = GROUP_TITLES.get(grp[0], grp[0]) if grp else ""
                    self.cb_add.addItem(f"{inst}（{title}）", inst)
        self.cb_add.setCurrentIndex(0)
        self.cb_add.blockSignals(False)

    def _on_add(self, idx: int) -> None:
        inst = self.cb_add.itemData(idx)
        if not inst:
            return
        self._instances.append(inst)
        self._rebuild()
        if inst in self._parents:
            self._parents[inst].setExpanded(True)
            self.tree.scrollToItem(self._parents[inst])
        self.changed.emit()

    def _on_remove(self) -> None:
        it = self.tree.currentItem()
        if it is None:
            return
        top = it if it.parent() is None else it.parent()
        inst = top.text(0)
        for k in list(self._sel):
            if k[0] == inst:
                self._sel[k] = ""
        self._instances = [i for i in self._instances if i != inst]
        self._rebuild()
        self.changed.emit()

    def _on_pick(self, key: tuple[str, str], cb: QComboBox) -> None:
        self._sel[key] = cb.currentData() or ""
        self._refresh_status()
        self.changed.emit()

    def _refresh_status(self) -> None:
        t = self._table
        if t is None:
            return
        issues = self.issues()
        by_key: dict[tuple[str, str], list[PinIssue]] = {}
        for x in issues:
            by_key.setdefault((x.inst, x.signal), []).append(x)
        changed = 0
        for inst, parent in self._parents.items():
            bad = False
            parts = []
            for i in range(parent.childCount()):
                ch = parent.child(i)
                sig = ch.text(0)
                key = (inst, sig)
                pad = self._sel.get(key, "")
                old = t.assigned.get(key, "")
                if pad:
                    parts.append(f"{sig}={pad}")
                iss = by_key.get(key, [])
                if pad != old:
                    changed += 1
                if iss:
                    txt = "；".join(x.text for x in iss)
                    color = _RED if any(x.level == "error" for x in iss) else _ORANGE
                    bad = bad or color == _RED
                elif pad != old:
                    txt = f"已修改（原 {old}）" if old and pad else ("新增" if pad else f"已取消（原 {old}）")
                    color = _BLUE
                elif key in t.commented:
                    txt, color = "原 pinmux.c 中已注释，生成后保持注释", _GREY
                else:
                    txt, color = (t.alias_for(inst, pad) if pad else ""), _GREY
                ch.setText(2, txt)
                ch.setForeground(2, QBrush(color))
            parent.setText(1, "  ".join(parts) or UNUSED)
            parent.setForeground(0, QBrush(_RED if bad else QColor("#24292F")))
            if bad:
                parent.setExpanded(True)
        errs = sum(1 for x in issues if x.level == "error")
        warns = sum(1 for x in issues if x.level == "warn")
        msg = f"{len(self._parents)} 个外设"
        msg += f"，已修改 {changed} 处" if changed else "，与板卡方案一致"
        if errs:
            msg += f"，{errs} 处冲突（红色，必须改掉才能生成）"
        if warns:
            msg += f"，{warns} 处提醒（橙色）"
        if t.notes:
            msg += "\n" + "\n".join(t.notes)
        self.lbl_summary.setText(msg)
        self.lbl_summary.setStyleSheet("color: #CF222E;" if errs else "")


__all__ = ["PinTableWidget"]

_ = Qt  # 保留导入（部分 PySide6 版本 QTreeWidget 依赖 Qt 枚举初始化）
