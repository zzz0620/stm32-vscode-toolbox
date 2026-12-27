"""界面公共组件：样式表、可拖拽输入框、自动换行按钮布局、状态着色与页面基类。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGroupBox,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from core.backup import BackupManager
from ui.app_state import AppState
from ui.task_runner import TaskContext, TaskRunner

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #FFFFFF;
    color: #1F2328;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 9pt;
}
QListWidget#NavList {
    background-color: #F6F7F9;
    border: none;
    border-right: 1px solid #D0D7DE;
    outline: none;
    padding-top: 6px;
}
QListWidget#NavList::item { padding: 11px 16px; border-left: 3px solid transparent; color: #24292F; }
QListWidget#NavList::item:hover { background-color: #EAEEF2; }
QListWidget#NavList::item:selected {
    background-color: #FFFFFF; color: #0969DA; font-weight: 600; border-left: 3px solid #0969DA;
}
QGroupBox {
    font-weight: 600; border: 1px solid #D0D7DE; border-radius: 4px;
    margin-top: 10px; padding: 10px; background-color: #FFFFFF;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #1F2328; }
QPushButton {
    background-color: #F6F8FA; border: 1px solid #D0D7DE; border-radius: 4px; padding: 5px 12px; color: #24292F;
}
QPushButton:hover { background-color: #EEF1F4; border-color: #AFB8C1; }
QPushButton:pressed { background-color: #E2E6EA; }
QPushButton:disabled { color: #8C959F; background-color: #F6F8FA; }
QPushButton#PrimaryBtn { background-color: #0969DA; border: 1px solid #0969DA; color: #FFFFFF; font-weight: 600; }
QPushButton#PrimaryBtn:hover { background-color: #0860CA; }
QPushButton#PrimaryBtn:disabled { background-color: #8CB9EE; border-color: #8CB9EE; }
QPushButton#DangerBtn { background-color: #FFFFFF; border: 1px solid #CF222E; color: #CF222E; }
QPushButton#ModeBtn { padding: 8px 18px; font-weight: 600; background-color: #F6F8FA; color: #57606A; }
QPushButton#ModeBtn:checked { background-color: #DDF4FF; border: 2px solid #0969DA; color: #0969DA; }
QPushButton#ModeBtn:hover:!checked { background-color: #EEF1F4; }
QPushButton#DangerBtn:hover { background-color: #FFEBE9; }
QLineEdit, QComboBox, QPlainTextEdit { border: 1px solid #D0D7DE; border-radius: 4px; padding: 4px 6px; background-color: #FFFFFF; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: #0969DA; }
QTableWidget {
    border: 1px solid #D0D7DE; gridline-color: #EAEEF2; selection-background-color: #DDF4FF;
    selection-color: #1F2328; alternate-background-color: #FAFBFD;
}
QHeaderView::section {
    background-color: #F6F8FA; border: none; border-right: 1px solid #D0D7DE; border-bottom: 1px solid #D0D7DE;
    padding: 5px 8px; font-weight: 600; color: #24292F;
}
QTabWidget::pane { border: 1px solid #D0D7DE; border-radius: 4px; top: -1px; }
QTabBar::tab {
    background-color: #F6F8FA; border: 1px solid #D0D7DE; padding: 6px 14px; margin-right: 2px;
    border-top-left-radius: 4px; border-top-right-radius: 4px;
}
QTabBar::tab:selected { background-color: #FFFFFF; border-bottom-color: #FFFFFF; color: #0969DA; font-weight: 600; }
QProgressBar { border: 1px solid #D0D7DE; border-radius: 4px; text-align: center; background-color: #F6F8FA; height: 18px; }
QProgressBar::chunk { background-color: #0969DA; }
QPlainTextEdit#LogView {
    background-color: #FAFBFD; font-family: "Consolas", "Cascadia Mono", monospace; font-size: 8.5pt; border: 1px solid #D0D7DE;
}
QLabel#Hint { color: #57606A; }
QLabel#HintBlue { color: #0969DA; }
QLabel#HintWarn { color: #9A6700; }
"""

# 单选 / 复选框的选中标记：windows11 风格在应用了全局样式表后不画单选圆点（选中和没选中看起来一样），
# 这里用 ::indicator 自己画。图标是运行时写出的小 SVG，打包 exe 不需要额外资源文件。
_INDICATOR_SVGS = {
    "radio_on": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle cx="8" cy="8" r="7" fill="#FFFFFF" stroke="#0969DA" stroke-width="1.5"/><circle cx="8" cy="8" r="3.8" fill="#0969DA"/></svg>',
    "radio_off": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle cx="8" cy="8" r="7" fill="#FFFFFF" stroke="#8C959F" stroke-width="1.2"/></svg>',
    "radio_off_dis": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle cx="8" cy="8" r="7" fill="#F6F8FA" stroke="#D0D7DE" stroke-width="1.2"/></svg>',
    "radio_on_dis": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle cx="8" cy="8" r="7" fill="#F6F8FA" stroke="#AFB8C1" stroke-width="1.2"/><circle cx="8" cy="8" r="3.8" fill="#AFB8C1"/></svg>',
    "check_on": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect x="0.75" y="0.75" width="14.5" height="14.5" rx="3" fill="#0969DA" stroke="#0969DA" stroke-width="1.5"/><path d="M4 8.2l2.6 2.6L12 5.4" fill="none" stroke="#FFFFFF" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "check_off": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect x="0.75" y="0.75" width="14.5" height="14.5" rx="3" fill="#FFFFFF" stroke="#8C959F" stroke-width="1.2"/></svg>',
    "check_off_dis": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect x="0.75" y="0.75" width="14.5" height="14.5" rx="3" fill="#F6F8FA" stroke="#D0D7DE" stroke-width="1.2"/></svg>',
    "check_on_dis": '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect x="0.75" y="0.75" width="14.5" height="14.5" rx="3" fill="#AFB8C1" stroke="#AFB8C1" stroke-width="1.5"/><path d="M4 8.2l2.6 2.6L12 5.4" fill="none" stroke="#FFFFFF" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
}


def indicator_stylesheet() -> str:
    """生成单选 / 复选框标记的样式（SVG 写到程序数据目录）；写不了文件时返回空串，退回系统默认样式。"""
    from core.paths import app_home

    d = app_home() / "ui_icons"
    try:
        d.mkdir(parents=True, exist_ok=True)
        for name, svg in _INDICATOR_SVGS.items():
            f = d / f"{name}.svg"
            if not f.is_file() or f.read_text(encoding="utf-8") != svg:
                f.write_text(svg, encoding="utf-8")
    except OSError:
        return ""
    u = lambda n: (d / f"{n}.svg").as_posix()  # noqa: E731
    return f"""
QRadioButton, QCheckBox {{ spacing: 6px; }}
QRadioButton::indicator, QCheckBox::indicator {{ width: 16px; height: 16px; }}
QRadioButton::indicator:unchecked {{ image: url({u("radio_off")}); }}
QRadioButton::indicator:checked {{ image: url({u("radio_on")}); }}
QRadioButton::indicator:unchecked:disabled {{ image: url({u("radio_off_dis")}); }}
QRadioButton::indicator:checked:disabled {{ image: url({u("radio_on_dis")}); }}
QCheckBox::indicator:unchecked {{ image: url({u("check_off")}); }}
QCheckBox::indicator:checked {{ image: url({u("check_on")}); }}
QCheckBox::indicator:unchecked:disabled {{ image: url({u("check_off_dis")}); }}
QCheckBox::indicator:checked:disabled {{ image: url({u("check_on_dis")}); }}
"""


MONO_STYLE = "font-family: 'Consolas', 'Cascadia Mono', monospace; font-size: 8.5pt; background-color: #FAFBFD;"

STATUS_COLORS = {
    "ok": "#1A7F37",
    "recommended": "#1A7F37",
    "warning": "#9A6700",
    "redundant": "#9A6700",
    "orphan": "#BC4C00",
    "conflict": "#CF222E",
    "missing": "#CF222E",
    "HIGH": "#CF222E",
    "INFO": "#0969DA",
}


def set_status_item(item, status: str) -> None:
    color = STATUS_COLORS.get(status)
    if color:
        item.setForeground(QColor(color))
        font = item.font()
        font.setBold(True)
        item.setFont(font)


class DropLineEdit(QLineEdit):
    """支持拖拽本地文件/目录填充路径的输入框。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # type: ignore[override]
        urls = event.mimeData().urls()
        if urls and urls[0].toLocalFile():
            self.setText(urls[0].toLocalFile())
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class FlowLayout(QLayout):
    """自动换行的按钮行（窗口变窄时按钮折到下一行，不再横向挤压或撑出滚动条）。"""

    def __init__(self, parent: Optional[QWidget] = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QWidgetItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # type: ignore[override]
        self._items.append(item)

    def count(self) -> int:  # type: ignore[override]
        return len(self._items)

    def itemAt(self, index: int):  # type: ignore[override]
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # type: ignore[override]
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # type: ignore[override]
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # type: ignore[override]
        return True

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # type: ignore[override]
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # type: ignore[override]
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for it in self._items:
            # 用 isHidden() 而不是 isVisible()：窗口首次 show() 时布局先于子控件显示执行，
            # 此刻按钮的 isVisible() 仍为 False，若据此跳过，按钮会停在默认 640x480 几何上被父容器裁掉。
            if it.widget() is not None and it.widget().isHidden():
                continue
            hint = it.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > eff.right() + 1 and line_h > 0:
                x = eff.x()
                y += line_h + self._spacing
                next_x = x + hint.width() + self._spacing
                line_h = 0
            if not test_only:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


def button_row(*widgets: QWidget) -> QWidget:
    holder = QWidget()
    flow = FlowLayout(holder)
    for w in widgets:
        flow.addWidget(w)
    holder.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return holder


def title_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-size: 13pt; font-weight: 600;")
    lbl.setWordWrap(True)
    return lbl


def hint_label(text: str, kind: str = "Hint") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName(kind)
    lbl.setWordWrap(True)
    return lbl


def option_checkbox(title: str, effect: str, checked: bool) -> tuple[QWidget, QCheckBox]:
    """短标题复选框 + 自动换行的效果说明（长文本不再撑宽窗口）。"""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 2)
    lay.setSpacing(1)
    chk = QCheckBox(title)
    chk.setChecked(checked)
    lay.addWidget(chk)
    if effect:
        lbl = hint_label(effect)
        lbl.setStyleSheet("padding-left: 20px; font-size: 8.5pt;")
        lay.addWidget(lbl)
    return box, chk


def make_table(headers: list[str], stretch_cols: Iterable[int] = (), min_height: int = 0) -> QTableWidget:
    tbl = QTableWidget(0, len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.setAlternatingRowColors(True)
    tbl.verticalHeader().setVisible(False)
    hdr = tbl.horizontalHeader()
    stretch = set(stretch_cols)
    for i in range(len(headers)):
        hdr.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i in stretch else QHeaderView.ResizeMode.ResizeToContents)
    if min_height:
        tbl.setMinimumHeight(min_height)
    return tbl


def wrap_scroll(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setWidget(inner)
    return sa


def group(title: str) -> QGroupBox:
    return QGroupBox(title)


@dataclass
class AppContext:
    state: AppState
    runner: TaskRunner
    backup_mgr: BackupManager
    log: Callable[[str], None]
    app_dir: Path


class BasePage(QWidget):
    """页面基类：统一的日志、对话框、文件对话框起始目录与后台任务入口。"""

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.state = ctx.state
        self.runner = ctx.runner
        self.backup_mgr = ctx.backup_mgr

    def log(self, msg: str) -> None:
        self.ctx.log(msg)

    def info(self, title: str, msg: str) -> None:
        QMessageBox.information(self, title, msg)

    def warn(self, title: str, msg: str) -> None:
        QMessageBox.warning(self, title, msg)

    def ask(self, title: str, msg: str, danger: bool = False) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(msg)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def dialog_dir(self, hint: str = "") -> str:
        if hint:
            p = Path(hint)
            if p.is_dir():
                return str(p)
            if p.parent.is_dir():
                return str(p.parent)
        root = self.state.install_root()
        if root.is_dir():
            return str(root)
        return str(Path.home())

    def documents_dir(self) -> Path:
        docs = Path.home() / "Documents"
        return docs if docs.is_dir() else Path.home()

    def run_task(
        self,
        key: str,
        desc: str,
        fn: Callable[[TaskContext], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        widgets: Iterable[Optional[QWidget]] = (),
        on_error: Optional[Callable[[BaseException, str], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        on_finally: Optional[Callable[[], None]] = None,
    ) -> bool:
        return self.runner.start(key, desc, fn, on_done, on_error, on_progress, widgets, on_finally)

    def files_changed(self) -> None:
        """写盘类操作完成后通知备份页刷新快照列表。"""
        self.state.snapshots_changed.emit()
