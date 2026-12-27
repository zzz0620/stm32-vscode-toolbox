"""「串口 / RTT 曲线」子页：串口终端 + 多通道实时曲线，数据来源可选 USB 串口、TCP（无线 DAP 等）或 RTT（经 OpenOCD）。

- USB 串口：DAPLink / CMSIS-DAP 自带的虚拟串口（VCOM）、USB 转串口模块、CherryUSB CDC 等；
- TCP：windowsair/wireless-esp8266-dap（及 ESP32 版）的 UART TCP Bridge，默认端口 1234，连接后第一包发送波特率文本即可改波特率；
  其它 ESP32 网络串口透传同理；
- RTT：不占用串口，下位机用 SEGGER_RTT_printf 打印。工具箱启动 OpenOCD（参数取自「烧录与调试」子页），
  从 ELF 里找到 _SEGGER_RTT 控制块地址，把 RTT 通道 0 转成本机 TCP 端口再读取。芯片照常运行，不复位。

数据格式见 core.serial_plot：CSV / 空格分隔、``前缀:1,2,3``、``名字=数值`` 键值对、VOFA+ JustFloat 二进制。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCharts import QChart, QChartView, QLineSeries, QValueAxis
from PySide6.QtCore import QPointF, QProcess, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter, QPen
from PySide6.QtNetwork import QAbstractSocket, QTcpSocket
from PySide6.QtSerialPort import QSerialPort, QSerialPortInfo
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from core.elf_audit import read_elf_header, resolve_binutils_for_elf
from core.flash_ops import diagnose_openocd_output, is_hpm_config, openocd_base_command
from core.serial_plot import ChannelStore, StreamParser, find_rtt_control_block, parse_text_line, rtt_openocd_command
from ui.common import MONO_STYLE, AppContext, BasePage, DropLineEdit, button_row, group, hint_label, make_table

# 曲线颜色：固定顺序分配、不循环（第 9 个及以后的通道只列数值不画线）。浅色背景下验证过色盲可区分的 8 色顺序
SERIES_COLORS = ["#257DE0", "#F47230", "#00B894", "#F2A600", "#EE7FAC", "#008A17", "#6A4CE2", "#EC4647"]
GRID_COLOR = "#EAEEF2"
AXIS_TEXT = "#57606A"
BAUDS = ["9600", "57600", "115200", "230400", "460800", "921600", "1000000", "2000000"]
RTT_PORT = 19021
SRC_SERIAL, SRC_TCP, SRC_RTT = 0, 1, 2


class SerialPlotTab(BasePage):
    def __init__(self, ctx: AppContext, ocd_args_provider: Optional[Callable[[], Optional[dict]]] = None) -> None:
        super().__init__(ctx)
        self.ocd_args_provider = ocd_args_provider  # 返回「烧录与调试」子页的 OpenOCD 参数（RTT 用）
        self.store = ChannelStore(2000)
        self.parser = StreamParser("text")
        self.serial: Optional[QSerialPort] = None
        self.sock: Optional[QTcpSocket] = None
        self.ocd: Optional[QProcess] = None
        self._series: dict[str, QLineSeries] = {}
        self._rows: dict[str, int] = {}
        self._dirty = False
        self._term_pending: list[str] = []
        self._rx_bytes = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(
            hint_label(
                "下位机每行打印一组数据即可画曲线：「1.2,3.4,5」、「yaw=1.2 pitch=3.4」或「data:1,2,3」（VOFA+ FireWater）；"
                "也支持 VOFA+ JustFloat 二进制。普通日志照常显示在下方终端里。"
            )
        )

        # ---------------- 连接 ----------------
        box = group("数据来源")
        g = QGridLayout(box)
        self.cb_src = QComboBox()
        self.cb_src.addItems(["USB 串口（含 DAPLink 虚拟串口）", "TCP（无线 DAP 串口桥 / ESP32 透传）", "RTT（经 OpenOCD，不占串口）"])
        self.cb_src.currentIndexChanged.connect(self._on_src_changed)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._serial_panel())
        self.stack.addWidget(self._tcp_panel())
        self.stack.addWidget(self._rtt_panel())
        self.cb_fmt = QComboBox()
        self.cb_fmt.addItems(["文本（CSV / 键值对）", "JustFloat 二进制（VOFA+）"])
        self.cb_fmt.currentIndexChanged.connect(self._on_fmt_changed)
        self.btn_conn = QPushButton("连接")
        self.btn_conn.setObjectName("PrimaryBtn")
        self.btn_conn.clicked.connect(self._toggle_connect)
        self.lbl_status = QLabel("未连接")
        self.lbl_status.setStyleSheet(f"color: {AXIS_TEXT};")
        g.addWidget(QLabel("来源："), 0, 0)
        g.addWidget(self.cb_src, 0, 1)
        g.addWidget(QLabel("数据格式："), 0, 2)
        g.addWidget(self.cb_fmt, 0, 3)
        g.addWidget(self.stack, 1, 0, 1, 4)
        g.addWidget(button_row(self.btn_conn, self.lbl_status), 2, 0, 1, 4)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        layout.addWidget(box)

        # ---------------- 曲线 + 通道表 ----------------
        self.chart = QChart()
        self.chart.setBackgroundBrush(QColor("#FFFFFF"))
        self.chart.setMargins(self.chart.margins().__class__(4, 4, 4, 4))
        self.chart.legend().setAlignment(Qt.AlignmentFlag.AlignTop)
        self.chart.legend().setLabelColor(QColor("#1F2328"))
        self.ax_x = QValueAxis()
        self.ax_y = QValueAxis()
        for ax in (self.ax_x, self.ax_y):
            ax.setGridLineColor(QColor(GRID_COLOR))
            ax.setLinePenColor(QColor("#D0D7DE"))
            ax.setLabelsColor(QColor(AXIS_TEXT))
            ax.setMinorGridLineVisible(False)
        self.ax_x.setLabelFormat("%d")
        self.ax_x.setTitleText("样本序号")
        self.ax_x.setTitleBrush(QColor(AXIS_TEXT))
        self.chart.addAxis(self.ax_x, Qt.AlignmentFlag.AlignBottom)
        self.chart.addAxis(self.ax_y, Qt.AlignmentFlag.AlignLeft)
        self.ax_x.setRange(0, self.store.capacity)
        self.ax_y.setRange(-1, 1)
        self.view = QChartView(self.chart)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setMinimumHeight(260)

        self.tbl = make_table(["显示", "通道", "最新值"], stretch_cols=(1, 2))
        self.tbl.setMaximumWidth(260)
        self.tbl.itemChanged.connect(self._on_item_changed)
        top = QSplitter(Qt.Orientation.Horizontal)
        top.addWidget(self.view)
        top.addWidget(self.tbl)
        top.setStretchFactor(0, 4)
        top.setStretchFactor(1, 1)

        self.spin_pts = QSpinBox()
        self.spin_pts.setRange(100, 50000)
        self.spin_pts.setSingleStep(500)
        self.spin_pts.setValue(2000)
        self.spin_pts.setSuffix(" 点")
        self.spin_pts.valueChanged.connect(self._on_capacity)
        self.chk_pause = QCheckBox("暂停刷新（数据继续接收）")
        self.chk_auto_y = QCheckBox("Y 轴自动缩放")
        self.chk_auto_y.setChecked(True)
        btn_clear = QPushButton("清空曲线")
        btn_clear.clicked.connect(self._clear_plot)
        btn_csv = QPushButton("导出 CSV...")
        btn_csv.clicked.connect(self._export_csv)

        # ---------------- 终端 ----------------
        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        self.term.setMaximumBlockCount(3000)
        self.term.setStyleSheet(MONO_STYLE)
        self.term.setPlaceholderText("收到的文本（含不是数据的日志行）显示在这里")
        self.ed_send = QLineEdit()
        self.ed_send.setPlaceholderText("发送到下位机（回车发送）")
        self.ed_send.returnPressed.connect(self._send)
        self.cb_eol = QComboBox()
        self.cb_eol.addItems(["\\r\\n", "\\n", "无换行"])
        btn_send = QPushButton("发送")
        btn_send.clicked.connect(self._send)
        btn_term_clear = QPushButton("清空终端")
        btn_term_clear.clicked.connect(self.term.clear)
        self.chk_show_data = QCheckBox("终端也显示数据行")

        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.term)
        srow = QHBoxLayout()
        srow.addWidget(self.ed_send, stretch=1)
        srow.addWidget(self.cb_eol)
        srow.addWidget(btn_send)
        srow.addWidget(btn_term_clear)
        srow.addWidget(self.chk_show_data)
        bl.addLayout(srow)

        vs = QSplitter(Qt.Orientation.Vertical)
        vs.addWidget(top)
        vs.addWidget(bottom)
        vs.setStretchFactor(0, 3)
        vs.setStretchFactor(1, 2)
        layout.addWidget(button_row(QLabel("显示最近："), self.spin_pts, self.chk_auto_y, self.chk_pause, btn_clear, btn_csv))
        layout.addWidget(vs, stretch=1)

        self.timer = QTimer(self)
        self.timer.setInterval(40)  # 约 25 帧 / 秒
        self.timer.timeout.connect(self._redraw)
        self.timer.start()
        self._on_src_changed(0)

    # ------------------------------------------------------------------
    # 来源面板
    def _serial_panel(self) -> QWidget:
        w = QWidget()
        g = QGridLayout(w)
        g.setContentsMargins(0, 0, 0, 0)
        self.cb_port = QComboBox()
        self.cb_port.setMinimumWidth(260)
        btn_ref = QPushButton("刷新串口")
        btn_ref.clicked.connect(self._refresh_ports)
        self.cb_baud = QComboBox()
        self.cb_baud.setEditable(True)
        self.cb_baud.addItems(BAUDS)
        self.cb_baud.setCurrentText("115200")
        g.addWidget(QLabel("串口："), 0, 0)
        g.addWidget(self.cb_port, 0, 1)
        g.addWidget(btn_ref, 0, 2)
        g.addWidget(QLabel("波特率："), 0, 3)
        g.addWidget(self.cb_baud, 0, 4)
        g.setColumnStretch(1, 1)
        self._refresh_ports()
        return w

    def _tcp_panel(self) -> QWidget:
        w = QWidget()
        g = QGridLayout(w)
        g.setContentsMargins(0, 0, 0, 0)
        self.ed_host = QLineEdit("dap.local")
        self.ed_host.setToolTip("无线 DAP 的 mDNS 名字或 IP 地址")
        self.spin_tcp = QSpinBox()
        self.spin_tcp.setRange(1, 65535)
        self.spin_tcp.setValue(1234)
        self.ed_tcp_baud = QLineEdit("115200")
        self.ed_tcp_baud.setToolTip("连接后先发送这个数字设置串口桥的波特率（windowsair 无线 DAP 的约定）；留空则不发送")
        g.addWidget(QLabel("地址："), 0, 0)
        g.addWidget(self.ed_host, 0, 1)
        g.addWidget(QLabel("端口："), 0, 2)
        g.addWidget(self.spin_tcp, 0, 3)
        g.addWidget(QLabel("首包波特率："), 0, 4)
        g.addWidget(self.ed_tcp_baud, 0, 5)
        g.addWidget(
            hint_label("windowsair/wireless-esp8266-dap：固件里打开 USE_UART_BRIDGE 后，串口桥端口默认 1234，下位机串口接 DAP 的 RX / TX。"),
            1, 0, 1, 6,
        )
        g.setColumnStretch(1, 1)
        return w

    def _rtt_panel(self) -> QWidget:
        w = QWidget()
        g = QGridLayout(w)
        g.setContentsMargins(0, 0, 0, 0)
        self.ed_elf = DropLineEdit()
        self.ed_elf.setPlaceholderText("拖入正在运行的固件 .elf（用来找 _SEGGER_RTT 控制块地址）")
        btn_elf = QPushButton("选择 .elf...")
        btn_elf.clicked.connect(self._browse_elf)
        g.addWidget(QLabel("ELF："), 0, 0)
        g.addWidget(self.ed_elf, 0, 1)
        g.addWidget(btn_elf, 0, 2)
        g.addWidget(
            hint_label(
                "OpenOCD、下载器与芯片脚本使用「烧录与调试」子页里的设置。下载器同一时间只能被一个程序打开：VS Code 调试或 SES 连着时请先断开。"
                "HPM 工程在 CMakeLists.txt 里 set(CONFIG_SEGGER_RTT 1)；STM32 加入 SEGGER_RTT.c。"
            ),
            1, 0, 1, 3,
        )
        g.setColumnStretch(1, 1)
        return w

    def _refresh_ports(self) -> None:
        cur = self.cb_port.currentData()
        self.cb_port.clear()
        for info in QSerialPortInfo.availablePorts():
            desc = info.description() or info.manufacturer() or ""
            self.cb_port.addItem(f"{info.portName()}  {desc}".strip(), userData=info.portName())
        if not self.cb_port.count():
            self.cb_port.addItem("没有找到串口", userData="")
        idx = self.cb_port.findData(cur) if cur else -1
        if idx >= 0:
            self.cb_port.setCurrentIndex(idx)

    def _browse_elf(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择正在运行的固件 ELF", self.dialog_dir(self.ed_elf.text().strip()), "ELF (*.elf);;All (*.*)")
        if chosen:
            self.ed_elf.setText(chosen)

    def _on_src_changed(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)

    def _on_fmt_changed(self, idx: int) -> None:
        self.parser = StreamParser("justfloat" if idx == 1 else "text")

    # ------------------------------------------------------------------
    # 连接 / 断开
    def _connected(self) -> bool:
        return bool(
            (self.serial is not None and self.serial.isOpen())
            or (self.sock is not None and self.sock.state() != QAbstractSocket.SocketState.UnconnectedState)
            or (self.ocd is not None and self.ocd.state() != QProcess.ProcessState.NotRunning)
        )

    def _set_status(self, text: str, color: str = AXIS_TEXT) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(f"color: {color};")

    def _toggle_connect(self) -> None:
        if self._connected():
            self.disconnect_source()
            return
        self.parser.reset()
        self._rx_bytes = 0
        src = self.cb_src.currentIndex()
        if src == SRC_SERIAL:
            self._open_serial()
        elif src == SRC_TCP:
            self._open_tcp(self.ed_host.text().strip(), self.spin_tcp.value(), self.ed_tcp_baud.text().strip())
        else:
            self._open_rtt()

    def _lock_inputs(self, on: bool) -> None:
        for w in (self.cb_src, self.stack, self.cb_fmt):
            w.setEnabled(not on)
        self.btn_conn.setText("断开" if on else "连接")

    def _open_serial(self) -> None:
        port = self.cb_port.currentData()
        if not port:
            self.warn("提示", "没有可用的串口：插上下载器 / USB 转串口后点「刷新串口」。")
            return
        try:
            baud = int(self.cb_baud.currentText().strip())
        except ValueError:
            self.warn("提示", "波特率必须是整数。")
            return
        sp = QSerialPort(self)
        sp.setPortName(port)
        sp.setBaudRate(baud)
        sp.setDataBits(QSerialPort.DataBits.Data8)
        sp.setParity(QSerialPort.Parity.NoParity)
        sp.setStopBits(QSerialPort.StopBits.OneStop)
        sp.setFlowControl(QSerialPort.FlowControl.NoFlowControl)
        if not sp.open(QSerialPort.OpenModeFlag.ReadWrite):
            self.warn("打不开串口", f"{port}：{sp.errorString()}\n\n串口被别的程序（串口助手、VOFA+、SES 终端）占用时也会打不开。")
            return
        sp.readyRead.connect(lambda: self._on_bytes(bytes(sp.readAll())))
        sp.errorOccurred.connect(self._on_serial_error)
        self.serial = sp
        self._lock_inputs(True)
        self._set_status(f"已连接 {port} @ {baud}", "#1A7F37")
        self.log(f"串口曲线：已打开 {port} @ {baud}")

    def _on_serial_error(self, err) -> None:
        if err == QSerialPort.SerialPortError.ResourceError:  # 拔掉了 USB
            self.disconnect_source()
            self._set_status("串口已断开（设备被拔出？）", "#CF222E")

    def _open_tcp(self, host: str, port: int, first_packet: str = "") -> None:
        if not host:
            self.warn("提示", "请填写地址。")
            return
        s = QTcpSocket(self)
        s.readyRead.connect(lambda: self._on_bytes(bytes(s.readAll())))

        def _on_conn() -> None:
            self._set_status(f"已连接 {host}:{port}", "#1A7F37")
            self.log(f"串口曲线：已连接 TCP {host}:{port}")
            if first_packet:
                s.write(first_packet.encode("ascii", errors="ignore"))

        def _on_err(e) -> None:
            if self.sock is s:
                if e == QAbstractSocket.SocketError.RemoteHostClosedError:
                    self._set_status(f"对方已断开（共收到 {self.store.count} 组数据）", AXIS_TEXT)
                else:
                    self._set_status(f"连接失败：{s.errorString()}", "#CF222E")
                self.disconnect_source(keep_status=True)

        s.connected.connect(_on_conn)
        s.errorOccurred.connect(_on_err)
        self.sock = s
        self._lock_inputs(True)
        self._set_status(f"正在连接 {host}:{port} ...")
        s.connectToHost(host, port)

    def _open_rtt(self) -> None:
        elf = self.ed_elf.text().strip()
        if not elf or not Path(elf).is_file():
            self.warn("提示", "RTT 需要正在运行的固件 .elf（用来找 _SEGGER_RTT 的地址）。")
            return
        args = self.ocd_args_provider() if self.ocd_args_provider else None
        if args is None:
            return
        sdks = ([self.state.current_hpm_sdk()] if self.state.current_hpm_sdk() else []) + self.state.hpm_sdks
        try:
            nm, _size, _arch = resolve_binutils_for_elf(elf, self.state.arm_bin_dirs(), [(s.nm_exe, s.size_exe) for s in sdks])
            riscv = read_elf_header(elf).arch.upper().startswith("RISC")
        except (OSError, ValueError) as exc:
            self.warn("无法读取 ELF", str(exc))
            return

        def _task(_c):
            return find_rtt_control_block(elf, nm)

        def _done(addr_size) -> None:
            addr, size = addr_size
            base = openocd_base_command(
                args["openocd_path"], args["interface_cfg"], args["target_cfg"], args["scripts_dir"], args["board_cfg"], args["adapter_khz"], ""
            )
            cmd = rtt_openocd_command(base, addr, size, RTT_PORT, 0, riscv=riscv)
            self._start_openocd(cmd, addr)

        def _err(exc: BaseException, _t: str) -> None:
            self.warn("找不到 RTT", str(exc))

        self.run_task("rtt_probe", "查找 RTT 控制块", _task, _done, [self.btn_conn], _err)

    def _start_openocd(self, cmd: list[str], addr: int) -> None:
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        buf = {"text": ""}

        def _out() -> None:
            text = bytes(p.readAll()).decode("utf-8", errors="replace")
            buf["text"] += text
            for ln in text.splitlines():
                if ln.strip():
                    self._term_pending.append(f"[openocd] {ln}")
            if self.sock is None and f"port {RTT_PORT}" in buf["text"].lower():
                self._open_tcp("127.0.0.1", RTT_PORT)
                self._set_status(f"RTT 已启动（控制块 0x{addr:08X}）", "#1A7F37")

        def _finished(code, _status) -> None:
            if self.ocd is p:
                hint = diagnose_openocd_output(buf["text"], any(is_hpm_config(c) for c in cmd))
                self._set_status(f"OpenOCD 已退出（退出码 {code}）", "#CF222E")
                if hint:
                    self._term_pending.append("排查建议：\n" + hint)
                self.disconnect_source(keep_status=True)

        p.readyRead.connect(_out)
        p.finished.connect(_finished)
        self.ocd = p
        self._lock_inputs(True)
        self._set_status("正在启动 OpenOCD 并连接芯片 ...")
        self.log("RTT：" + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        p.start(cmd[0], cmd[1:])

    def disconnect_source(self, keep_status: bool = False) -> None:
        if self.serial is not None:
            self.serial.close()
            self.serial.deleteLater()
            self.serial = None
        if self.sock is not None:
            s, self.sock = self.sock, None
            s.abort()
            s.deleteLater()
        if self.ocd is not None:
            p, self.ocd = self.ocd, None
            if p.state() != QProcess.ProcessState.NotRunning:
                p.kill()
                p.waitForFinished(2000)
            p.deleteLater()
        self._lock_inputs(False)
        if not keep_status:
            self._set_status("未连接")

    # ------------------------------------------------------------------
    # 数据
    def _on_bytes(self, data: bytes) -> None:
        self._rx_bytes += len(data)
        lines, samples = self.parser.feed(data)
        if samples:
            self.store.add(samples)
            self._dirty = True
        if lines:
            if self.chk_show_data.isChecked():
                self._term_pending.extend(lines)
            else:
                self._term_pending.extend(ln for ln in lines if parse_text_line(ln) is None)

    def _send(self) -> None:
        text = self.ed_send.text()
        eol = {"\\r\\n": "\r\n", "\\n": "\n"}.get(self.cb_eol.currentText(), "")
        payload = (text + eol).encode("utf-8")
        target = self.serial if self.serial is not None and self.serial.isOpen() else self.sock
        if target is None or (target is self.sock and self.ocd is not None):
            self.info("提示", "先连接串口或 TCP 再发送（RTT 模式下只接收）。")
            return
        target.write(payload)
        self._term_pending.append(f">> {text}")
        self.ed_send.clear()

    def _on_capacity(self, v: int) -> None:
        self.store.set_capacity(v)
        self._dirty = True

    def _clear_plot(self) -> None:
        self.store.clear()
        for s in self._series.values():
            self.chart.removeSeries(s)
        self._series.clear()
        self._rows.clear()
        self.tbl.setRowCount(0)
        self.ax_x.setRange(0, self.store.capacity)
        self.ax_y.setRange(-1, 1)

    def _export_csv(self) -> None:
        if not self.store.channels:
            self.info("提示", "还没有数据。")
            return
        dest, _ = QFileDialog.getSaveFileName(self, "导出曲线数据", str(self.documents_dir() / "serial_plot.csv"), "CSV (*.csv)")
        if dest:
            n = self.store.export_csv(dest)
            self.log(f"已导出 {n} 行曲线数据：{dest}")

    def _ensure_channel(self, name: str) -> None:
        if name in self._rows:
            return
        idx = len(self._rows)
        row = self.tbl.rowCount()
        self.tbl.blockSignals(True)
        self.tbl.insertRow(row)
        chk = QTableWidgetItem()
        plotted = idx < len(SERIES_COLORS)
        chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled if plotted else Qt.ItemFlag.ItemIsEnabled)
        if plotted:
            chk.setCheckState(Qt.CheckState.Checked)
            chk.setBackground(QColor(SERIES_COLORS[idx]))
        else:
            chk.setText("只列值")
            chk.setToolTip("超过 8 个通道时不再画线（颜色不循环，避免两条线同色认错）")
        chk.setData(Qt.ItemDataRole.UserRole, name)
        self.tbl.setItem(row, 0, chk)
        self.tbl.setItem(row, 1, QTableWidgetItem(name))
        self.tbl.setItem(row, 2, QTableWidgetItem(""))
        self.tbl.blockSignals(False)
        self._rows[name] = row
        if plotted:
            s = QLineSeries()
            s.setName(name)
            pen = QPen(QColor(SERIES_COLORS[idx]))
            pen.setWidthF(2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            s.setPen(pen)
            s.hovered.connect(lambda pt, on, n=name: QToolTip.showText(QCursor.pos(), f"{n}：{pt.y():.6g}（第 {int(pt.x())} 个样本）") if on else None)
            self.chart.addSeries(s)
            s.attachAxis(self.ax_x)
            s.attachAxis(self.ax_y)
            self._series[name] = s
        else:
            self.store.channels[name].visible = False

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        on = item.checkState() == Qt.CheckState.Checked
        if name in self._series:
            self._series[name].setVisible(on)
            self.store.channels[name].visible = on
            self._dirty = True

    def _redraw(self) -> None:
        if self._term_pending:
            self.term.appendPlainText("\n".join(self._term_pending[-500:]))
            self._term_pending.clear()
        if not self._dirty or self.chk_pause.isChecked():
            return
        self._dirty = False
        for name in self.store.channels:
            self._ensure_channel(name)
        xs = list(self.store.x)
        for name, s in self._series.items():
            ch = self.store.channels.get(name)
            if ch is None or not ch.visible:
                continue
            s.replace([QPointF(x, y) for x, y in zip(xs, ch.values) if y == y])
        latest = self.store.latest()
        for name, row in self._rows.items():
            v = latest.get(name, math.nan)
            it = self.tbl.item(row, 2)
            if it is not None:
                it.setText("" if v != v else f"{v:.6g}")
        if xs:
            self.ax_x.setRange(max(0, xs[-1] - self.store.capacity + 1), max(xs[-1], self.store.capacity - 1))
        if self.chk_auto_y.isChecked():
            lo, hi = self.store.y_range()
            self.ax_y.setRange(lo, hi)
        kb = self._rx_bytes / 1024
        if self._connected():
            base = self.lbl_status.text().split("｜")[0]
            self.lbl_status.setText(f"{base}｜已收 {kb:.1f} KB，{self.store.count} 组数据")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.disconnect_source()
        super().closeEvent(event)


__all__ = ["SerialPlotTab"]
