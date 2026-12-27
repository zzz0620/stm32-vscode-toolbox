"""「烧录与调试」子页：连接测试（只读）、固件烧录、复位连接、读芯片信息、全片擦除，STM32 与先楫 HPM 共用一组 OpenOCD 参数。

以前「环境体检」页的握手测试和这里各有一套 OpenOCD / 下载器 / 芯片输入框，现在合并到这里。
失败时按 OpenOCD 输出给出中文排查建议（core.flash_ops.diagnose_openocd_output）。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from core.flash_ops import FirmwareOpResult, HandshakeResult, list_hpm_scripts, run_openocd_firmware_op, test_connection
from ui.common import MONO_STYLE, AppContext, BasePage, DropLineEdit, button_row, group, hint_label

STM32_TARGETS = [
    "target/stm32h7x.cfg",
    "target/stm32h7x_dual_bank.cfg",
    "target/stm32f4x.cfg",
    "target/stm32f1x.cfg",
    "target/stm32g4x.cfg",
    "target/stm32l4x.cfg",
    "target/stm32f7x.cfg",
    "target/stm32g0x.cfg",
    "target/stm32u5x.cfg",
]
STM32_IFACES = ["interface/cmsis-dap.cfg", "interface/stlink.cfg", "interface/jlink.cfg"]
# 选 SDK 前的兜底列表（选了 sdk_env 后改为读取 hpm_sdk/boards/openocd 下实际存在的脚本）
HPM_PROBES_FALLBACK = ["probes/cmsis_dap.cfg", "probes/ft2232.cfg", "probes/jlink.cfg"]
HPM_SOCS_FALLBACK = ["soc/hpm6750-single-core.cfg", "soc/hpm6750-dual-core.cfg", "soc/hpm5300.cfg", "soc/hpm6280-single-core.cfg", "soc/hpm6360.cfg"]
SPEEDS = [("脚本默认", 0), ("4000 kHz", 4000), ("1000 kHz（杜邦线 / 长线推荐）", 1000), ("500 kHz", 500), ("100 kHz（救砖）", 100)]
_HPM_SDK_HINT = "HPM 平台需要 hpm_sdk/boards/openocd 脚本目录，请先在「先楫 HPM 工程」页顶部选择 sdk_env。"


class FlashTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(
            hint_label(
                "不用打开 VS Code / SES / CubeProgrammer，拖入 .elf / .hex / .bin 直接烧录。先点「连接测试」确认下载器和芯片都连上了；"
                "连不上时按下方给出的排查建议处理。先楫 HPM 走 JTAG，并且需要板卡脚本（Flash 定义在里面）。"
            )
        )

        box = group("目标与 OpenOCD 参数")
        g = QGridLayout(box)
        self.cb_platform = QComboBox()
        self.cb_platform.addItems(["STM32 (ARM xPack OpenOCD)", "先楫 HPM (RISC-V OpenOCD)"])
        self.cb_platform.currentIndexChanged.connect(self._on_platform_changed)
        self.ed_ocd = QLineEdit()
        self.ed_ocd.setPlaceholderText("默认跟随「VS Code 设置」页的 OpenOCD 路径 / 所选 HPM sdk_env")
        self.cb_iface = QComboBox()
        self.cb_iface.setEditable(True)
        self.cb_target = QComboBox()
        self.cb_target.setEditable(True)
        self.cb_board = QComboBox()
        self.cb_board.setEditable(True)
        self.cb_board.setToolTip("HPM 的 Flash（flash bank xpi0）定义在板卡脚本里；自定义板卡选工程 boards/<板卡>/<板卡>.cfg")
        self.btn_board = QPushButton("选 .cfg...")
        self.btn_board.clicked.connect(self._browse_board_cfg)
        self.lbl_board = QLabel("板卡脚本：")
        self.cb_speed = QComboBox()
        for text, khz in SPEEDS:
            self.cb_speed.addItem(text, userData=khz)
        self.ed_fw = DropLineEdit()
        self.ed_fw.setPlaceholderText("拖拽或选择待烧录固件：.elf / .hex / .bin")
        btn_fw = QPushButton("选择固件...")
        btn_fw.clicked.connect(self._browse_fw)
        self.ed_addr = QLineEdit()
        self.ed_addr.setPlaceholderText("仅 .bin 固件需要")
        rows = [
            (QLabel("芯片平台："), self.cb_platform, None),
            (QLabel("OpenOCD："), self.ed_ocd, None),
            (QLabel("下载器脚本："), self.cb_iface, None),
            (QLabel("目标 / SoC 脚本："), self.cb_target, None),
            (self.lbl_board, self.cb_board, self.btn_board),
            (QLabel("下载器速率："), self.cb_speed, None),
            (QLabel("固件文件："), self.ed_fw, btn_fw),
            (QLabel(".bin 起始地址："), self.ed_addr, None),
        ]
        for r, (label, w, btn) in enumerate(rows):
            g.addWidget(label, r, 0)
            if btn is None:
                g.addWidget(w, r, 1, 1, 2)
            else:
                g.addWidget(w, r, 1)
                g.addWidget(btn, r, 2)
        g.setColumnStretch(1, 1)
        layout.addWidget(box)

        self.btn_test = QPushButton("连接测试（只读）")
        self.btn_test.setToolTip("init; targets; shutdown：只连接，不擦写 Flash")
        self.btn_test.clicked.connect(self._run_test)
        self.btn_flash = QPushButton("一键烧录并校验复位")
        self.btn_flash.setObjectName("PrimaryBtn")
        self.btn_flash.clicked.connect(lambda: self._run("flash"))
        self.btn_reset = QPushButton("复位连接探测")
        self.btn_reset.setToolTip("Connect Under Reset：拉住硬件复位脚再连接（芯片程序跑飞、调试口被关掉时用）")
        self.btn_reset.clicked.connect(lambda: self._run("connect_under_reset"))
        self.btn_info = QPushButton("读取芯片 Flash / 内核信息")
        self.btn_info.clicked.connect(lambda: self._run("chip_info"))
        self.btn_erase = QPushButton("全片擦除救砖")
        self.btn_erase.setObjectName("DangerBtn")
        self.btn_erase.clicked.connect(lambda: self._run("mass_erase"))
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(lambda: self.runner.cancel("probe"))
        layout.addWidget(button_row(self.btn_test, self.btn_flash, self.btn_reset, self.btn_info, self.btn_erase, self.btn_cancel))

        self.lbl_result = hint_label("")
        self.lbl_result.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.lbl_result)
        self.txt = QPlainTextEdit()
        self.txt.setMinimumHeight(190)
        self.txt.setReadOnly(True)
        self.txt.setPlaceholderText("OpenOCD 命令与原始输出将在此显示...")
        self.txt.setStyleSheet(MONO_STYLE)
        layout.addWidget(self.txt, stretch=1)

        self._on_platform_changed(0)
        self.state.paths_changed.connect(self._fill_ocd_if_empty)
        self.state.hpm_sdks_changed.connect(self._fill_ocd_if_empty)
        self.state.hpm_sdk_selected.connect(self._on_hpm_sdk_selected)
        self.state.probe_detected.connect(self._on_probe_detected)

    # ------------------------------------------------------------------
    def _is_hpm(self) -> bool:
        return self.cb_platform.currentIndex() == 1

    def set_firmware(self, path: str) -> None:
        """一键识别跳转过来时调用：按 ELF 架构切换平台。"""
        self.ed_fw.setText(path)
        if path.lower().endswith(".elf"):
            try:
                from core.elf_audit import read_elf_header

                arch = read_elf_header(path).arch
            except (OSError, ValueError):
                return
            self.cb_platform.setCurrentIndex(1 if arch.upper().startswith("RISC") else 0)

    def _scripts_dir(self) -> str:
        sdk = self.state.current_hpm_sdk()
        return sdk.openocd_scripts_dir if sdk else ""

    def _fill_ocd_if_empty(self) -> None:
        if self.ed_ocd.text().strip():
            return
        if self._is_hpm():
            sdk = self.state.current_hpm_sdk()
            if sdk and sdk.openocd_exe:
                self.ed_ocd.setText(sdk.openocd_exe)
        elif self.state.paths.openocd:
            self.ed_ocd.setText(self.state.paths.openocd)

    def _on_probe_detected(self, probe: str) -> None:
        if self._is_hpm():
            return
        idx = self.cb_iface.findText("interface/stlink.cfg" if probe == "stlink" else "interface/cmsis-dap.cfg")
        if idx >= 0:
            self.cb_iface.setCurrentIndex(idx)

    def _on_hpm_sdk_selected(self) -> None:
        if self._is_hpm():
            self.ed_ocd.clear()
            self._fill_hpm_lists()
            self._fill_ocd_if_empty()

    def _fill_hpm_lists(self) -> None:
        probes, socs, boards = list_hpm_scripts(self._scripts_dir()) if self._scripts_dir() else ([], [], [])
        keep = (self.cb_iface.currentText(), self.cb_target.currentText(), self.cb_board.currentText())
        for cb, items, fallback, dft in (
            (self.cb_iface, probes, HPM_PROBES_FALLBACK, "probes/cmsis_dap.cfg"),
            (self.cb_target, socs, HPM_SOCS_FALLBACK, "soc/hpm6750-single-core.cfg"),
            (self.cb_board, boards, [], ""),
        ):
            cb.clear()
            cb.addItems(items or fallback)
            idx = cb.findText(dft)
            if idx >= 0:
                cb.setCurrentIndex(idx)
        for cb, old in zip((self.cb_iface, self.cb_target, self.cb_board), keep):
            if old and (cb.findText(old) >= 0 or Path(old).is_file()):
                cb.setEditText(old)

    def _on_platform_changed(self, _idx: int) -> None:
        """只有用户切换平台时才重置脚本与地址默认值（体检刷新不会覆盖手动输入）。"""
        hpm = self._is_hpm()
        self.cb_iface.clear()
        self.cb_target.clear()
        self.cb_board.clear()
        self.ed_ocd.clear()
        for w in (self.lbl_board, self.cb_board, self.btn_board):
            w.setVisible(hpm)
        if hpm:
            self._fill_hpm_lists()
            self.ed_addr.setText("0x80000000")
        else:
            self.cb_iface.addItems(STM32_IFACES)
            self.cb_target.addItems(STM32_TARGETS)
            self.ed_addr.setText("0x08000000")
        self._fill_ocd_if_empty()

    def _browse_fw(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择固件文件", self.dialog_dir(self.ed_fw.text().strip()), "Firmware (*.elf *.hex *.bin);;All (*.*)")
        if chosen:
            self.set_firmware(chosen)

    def _browse_board_cfg(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择板卡 OpenOCD 脚本（工程 boards/<板卡>/<板卡>.cfg）", self.dialog_dir(self.ed_fw.text().strip()), "OpenOCD cfg (*.cfg)")
        if chosen:
            self.cb_board.setEditText(chosen)

    # ------------------------------------------------------------------
    def openocd_args(self) -> dict | None:
        ocd = self.ed_ocd.text().strip()
        if not ocd or not Path(ocd).is_file():
            self.warn("提示", "请先填写有效的 openocd.exe 路径。")
            return None
        args = {
            "openocd_path": ocd,
            "interface_cfg": self.cb_iface.currentText().strip(),
            "target_cfg": self.cb_target.currentText().strip(),
            "scripts_dir": "",
            "board_cfg": "",
            "adapter_khz": int(self.cb_speed.currentData() or 0),
        }
        if self._is_hpm():
            scripts = self._scripts_dir()
            if not scripts:
                self.warn("提示", _HPM_SDK_HINT)
                return None
            board = self.cb_board.currentText().strip()
            args["scripts_dir"] = scripts
            args["board_cfg"] = board.replace("\\", "/") if board else ""
        return args

    def _show(self, ok_state: str, summary: str, hint: str, command: str, raw: str) -> None:
        color = {"ok": "#1A7F37", "warn": "#9A6700"}.get(ok_state, "#CF222E")
        self.lbl_result.setStyleSheet(f"font-weight: 600; color: {color};")
        self.lbl_result.setText(summary + (f"\n\n排查建议：\n{hint}" if hint else ""))
        self.txt.setPlainText(f"命令：{command}\n\n{raw}")

    def _start(self, desc: str, fn, done) -> None:
        self.lbl_result.setStyleSheet("")
        self.lbl_result.setText("正在通过 OpenOCD 执行，请稍候...")
        self.txt.clear()
        started = self.run_task(
            "probe", desc, fn, done,
            [self.btn_test, self.btn_flash, self.btn_reset, self.btn_info, self.btn_erase],
            on_finally=lambda: self.btn_cancel.setEnabled(False),
        )
        if started:
            self.btn_cancel.setEnabled(True)

    def _run_test(self) -> None:
        args = self.openocd_args()
        if args is None:
            return

        def _done(res: HandshakeResult) -> None:
            self.state.last_handshake = res
            st = {"CONNECTED": "ok", "PROBE_ONLY": "warn"}.get(res.status, "err")
            self._show(st, f"{res.summary}\n{res.detail}" if st == "ok" else res.summary, "" if st == "ok" else res.detail, res.command, res.raw_output)
            self.log(f"OpenOCD 连接测试 [{res.status}]：{res.summary}")

        self._start("OpenOCD 连接测试", lambda c: test_connection(**args, cancel=c.cancel), _done)

    def _run(self, action: str) -> None:
        args = self.openocd_args()
        if args is None:
            return
        fw, addr = self.ed_fw.text().strip(), self.ed_addr.text().strip()
        if action == "flash" and not fw:
            self.info("提示", "请先选择要烧录的 .elf / .hex / .bin 固件文件。")
            return
        if self._is_hpm() and action != "connect_under_reset" and not args["board_cfg"]:
            self.warn("提示", "先楫 HPM 需要板卡脚本（Flash 定义在里面）：请在「板卡脚本」里选择评估板，或点「选 .cfg...」选择工程 boards/ 里自定义板卡的 .cfg。")
            return
        if action == "mass_erase" and not self.ask("确认全片擦除", "全片擦除会清空目标芯片 Flash 中的全部程序与数据（所有 bank），无法恢复。确定继续？", danger=True):
            return

        def _done(res: FirmwareOpResult) -> None:
            self._show("ok" if res.ok else "err", res.summary, res.hint, res.command, res.raw_output)
            self.log(f"硬件操作 [{action}]：{res.summary}")

        self._start(
            f"OpenOCD {action}",
            lambda c: run_openocd_firmware_op(firmware_path=fw, bin_addr=addr, action=action, cancel=c.cancel, **args),
            _done,
        )


__all__ = ["FlashTab"]
