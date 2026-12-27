"""导航页「备份回滚」：配置快照备份与一键回滚。"""

from __future__ import annotations

import os

from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QPushButton, QTableWidgetItem, QVBoxLayout

from core.backup import BackupSnapshot
from core.winenv import read_user_path, write_user_path
from ui.common import AppContext, BasePage, button_row, hint_label, make_table, title_label


class BackupPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        self._snaps: list[BackupSnapshot] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(title_label("配置快照备份与一键回滚"), stretch=1)
        layout.addLayout(header)
        btn_refresh = QPushButton("刷新快照")
        btn_refresh.clicked.connect(self.refresh)
        self.btn_restore = QPushButton("一键还原选中快照")
        self.btn_restore.setObjectName("PrimaryBtn")
        self.btn_restore.clicked.connect(self._restore)
        btn_open = QPushButton("打开备份目录")
        btn_open.clicked.connect(self._open_dir)
        layout.addWidget(button_row(btn_refresh, self.btn_restore, btn_open))
        roots = "；".join(str(r) for r in self.backup_mgr.all_roots)
        layout.addWidget(hint_label(f"备份目录：{roots}\n每次还原前都会先把当前状态另存一张快照，还原操作本身也可以撤销。"))

        self.tbl = make_table(["快照时间", "类型", "标签", "目标路径", "说明"], stretch_cols=(3, 4))
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.tbl, stretch=1)
        self.state.snapshots_changed.connect(self.refresh)

    def on_show(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        self._snaps = self.backup_mgr.list_snapshots()
        self.tbl.setRowCount(len(self._snaps))
        for row, s in enumerate(self._snaps):
            kind = "User PATH" if s.kind == "user_path" else ("文件(新建前)" if not s.existed else "文件")
            for col, val in enumerate((s.timestamp, kind, s.tag, s.target, s.description)):
                self.tbl.setItem(row, col, QTableWidgetItem(val))

    def _restore(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._snaps):
            self.info("提示", "请先在列表中选择一条要还原的快照。")
            return
        snap = self._snaps[row]
        try:
            plan = self.backup_mgr.describe_restore(snap.snapshot_id)
        except Exception as exc:
            self.warn("无法还原", str(exc))
            return
        if plan.action == "noop":
            self.info("无需还原", plan.message)
            return
        if not self.ask("确认一键还原", f"时间：{snap.timestamp}\n说明：{snap.description}\n\n{plan.message}", danger=plan.action == "delete"):
            return
        sid = snap.snapshot_id
        mgr = self.backup_mgr

        def _done(msg: str) -> None:
            self.refresh()
            self.log(f"还原成功：{msg}")
            tail = "\n\n新开的终端 / 重启后的 VS Code 才会读取新的 User PATH。" if snap.kind == "user_path" else ""
            self.info("还原成功", msg + tail)

        self.run_task(
            "user_path" if snap.kind == "user_path" else "restore",
            "还原快照",
            lambda c: mgr.restore_snapshot(sid, user_path_writer=write_user_path, user_path_reader=read_user_path),
            _done,
            [self.btn_restore],
        )

    def _open_dir(self) -> None:
        self.backup_mgr.backup_root.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(self.backup_mgr.backup_root))  # type: ignore[attr-defined]
        except OSError as exc:
            self.warn("无法打开目录", str(exc))


__all__ = ["BackupPage"]
