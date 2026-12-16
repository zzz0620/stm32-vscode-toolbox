"""子页 5.3：独立固件烧录与芯片急救。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFileDialog, QGridLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from core.flash_ops import FirmwareOpResult, run_openocd_firmware_op
from core.hpm_support import HPM_PROBES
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
HPM_SOCS = [
    "soc/hpm6750-single-core.cfg",
    "soc/hpm6750-dual-core.cfg",
    "soc/hpm5300.cfg",
    "soc/hpm6280-single-core.cfg",
    "soc/hpm6300.cfg",
    "soc/hpm6800.cfg",
]


class FlashTab(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(
            hint_label("无需打开 VS Code / CubeProgrammer，直接拖入或选择 .elf / .hex / .bin 烧录；芯片误配 SWD 引脚连不上时可用「复位连接探测」或「全片擦除」。")
        )

        box = group("烧录目标与 OpenOCD 参数")
        g = QGridLayout(box)
        self.cb_platform = QComboBox()
        self.cb_platform.addItems(["STM32 (ARM xPack OpenOCD)", "先楫 HPM (RISC-V OpenOCD)"])
        self.cb_platform.currentIndexChanged.connect(self._on_platform_changed)
        self.ed_ocd = QLineEdit()
        self.ed_ocd.setPlaceholderText("默认跟随第 4 页 OpenOCD 路径 / 所选 HPM sdk_env")
        self.cb_iface = QComboBox()
        self.cb_iface.setEditable(True)
        self.cb_target = QComboBox()
        self.cb_target.setEditable(True)
        self.ed_fw = DropLineEdit()
        self.ed_fw.setPlaceholderText("拖拽或选择待烧录固件：.elf / .hex / .bin")
        btn_fw = QPushButton("选择固件...")
        btn_fw.clicked.connect(self._browse_fw)
        self.ed_addr = QLineEdit()
        self.ed_addr.setPlaceholderText("仅 .bin 固件需要")
        rows = [
            ("芯片平台：", self.cb_platform, None),
            ("OpenOCD：", self.ed_ocd, None),
            ("下载器脚本：", self.cb_iface, None),
            ("目标脚本：", self.cb_target, None),
            ("固件文件：", self.ed_fw, btn_fw),
            (".bin 起始地址：", self.ed_addr, None),
        ]
        for r, (label, w, btn) in enumerate(rows):
            g.addWidget(QLabel(label), r, 0)
            if btn is None:
                g.addWidget(w, r, 1, 1, 2)
            else:
                g.addWidget(w, r, 1)
                g.addWidget(btn, r, 2)
        g.setColumnStretch(1, 1)
        layout.addWidget(box)

        self.btn_flash = QPushButton("一键烧录并校验复位")
        self.btn_flash.setObjectName("PrimaryBtn")
        self.btn_flash.clicked.connect(lambda: self._run("flash"))
        self.btn_reset = QPushButton("复位连接探测")
        self.btn_reset.setToolTip("Connect Under Reset：拉住硬件复位脚截获 SWD")
        self.btn_reset.clicked.connect(lambda: self._run("connect_under_reset"))
        self.btn_info = QPushButton("读取芯片 Flash / 内核信息")
        self.btn_info.clicked.connect(lambda: self._run("chip_info"))
        self.btn_erase = QPushButton("全片擦除救砖")
        self.btn_erase.setObjectName("DangerBtn")
        self.btn_erase.clicked.connect(lambda: self._run("mass_erase"))
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(lambda: self.runner.cancel("probe"))
        layout.addWidget(button_row(self.btn_flash, self.btn_reset, self.btn_info, self.btn_erase, self.btn_cancel))

        self.txt = QPlainTextEdit()
        self.txt.setMinimumHeight(190)
        self.txt.setReadOnly(True)
        self.txt.setPlaceholderText("烧录与芯片急救输出将在此显示...")
        self.txt.setStyleSheet(MONO_STYLE)
        layout.addWidget(self.txt, stretch=1)

        self._on_platform_changed(0)
        self.state.paths_changed.connect(self._fill_ocd_if_empty)
        self.state.hpm_sdks_changed.connect(self._fill_ocd_if_empty)

    def _is_hpm(self) -> bool:
        return self.cb_platform.currentIndex() == 1

    def _fill_ocd_if_empty(self) -> None:
        if self.ed_ocd.text().strip():
            return
        if self._is_hpm():
            sdk = self.state.current_hpm_sdk()
            if sdk and sdk.openocd_exe:
                self.ed_ocd.setText(sdk.openocd_exe)
        elif self.state.paths.openocd:
            self.ed_ocd.setText(self.state.paths.openocd)

    def _on_platform_changed(self, _idx: int) -> None:
        """只有用户切换平台时才重置脚本与地址默认值（体检刷新不会覆盖手动输入）。"""
        self.cb_iface.clear()
        self.cb_target.clear()
        self.ed_ocd.clear()
        if self._is_hpm():
            self.cb_iface.addItems(list(HPM_PROBES.values()))
            self.cb_target.addItems(HPM_SOCS)
            self.ed_addr.setText("0x80000000")
        else:
            self.cb_iface.addItems(["interface/cmsis-dap.cfg", "interface/stlink.cfg", "interface/jlink.cfg"])
            self.cb_target.addItems(STM32_TARGETS)
            self.ed_addr.setText("0x08000000")
        self._fill_ocd_if_empty()

    def _browse_fw(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "选择固件文件", self.dialog_dir(self.ed_fw.text().strip()), "Firmware (*.elf *.hex *.bin);;All (*.*)")
        if chosen:
            self.ed_fw.setText(chosen)

    def _run(self, action: str) -> None:
        ocd = self.ed_ocd.text().strip()
        if not ocd or not Path(ocd).is_file():
            self.warn("提示", "请先填写有效的 openocd.exe 路径。")
            return
        iface, target = self.cb_iface.currentText().strip(), self.cb_target.currentText().strip()
        fw, addr = self.ed_fw.text().strip(), self.ed_addr.text().strip()
        if action == "flash" and not fw:
            self.info("提示", "请先选择要烧录的 .elf / .hex / .bin 固件文件。")
            return
        if action == "mass_erase" and not self.ask("确认全片擦除", "全片擦除会清空目标芯片 Flash 中的全部程序与数据（所有 bank），无法恢复。确定继续？", danger=True):
            return
        scripts = ""
        if self._is_hpm():
            sdk = self.state.current_hpm_sdk()
            scripts = sdk.openocd_scripts_dir if sdk else ""
            if not scripts:
                self.warn("提示", "HPM 平台需要 hpm_sdk/boards/openocd 脚本目录，请先在 HPM 子页选择 sdk_env。")
                return
        self.txt.setPlainText("正在通过 OpenOCD 执行硬件操作，请稍候...")

        def _done(res: FirmwareOpResult) -> None:
            self.txt.setPlainText(f"结果：{'[成功]' if res.ok else '[失败]'} {res.summary}\n命令：{res.command}\n\n{res.raw_output}")
            self.log(f"硬件操作 [{action}]：{res.summary}")

        started = self.run_task(
            "probe",
            f"OpenOCD {action}",
            lambda c: run_openocd_firmware_op(ocd, action, iface, target, fw, addr, scripts, cancel=c.cancel),
            _done,
            [self.btn_flash, self.btn_reset, self.btn_info, self.btn_erase],
            on_finally=lambda: self.btn_cancel.setEnabled(False),
        )
        if started:
            self.btn_cancel.setEnabled(True)


__all__ = ["FlashTab"]
