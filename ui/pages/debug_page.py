"""导航页「烧录与调试」：连接测试 / 烧录急救、串口与 RTT 曲线、Flash/RAM 内存审计（STM32 与 HPM 通用）。"""

from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout

from ui.common import AppContext, BasePage, title_label, wrap_scroll
from ui.pages.elf_tab import ElfTab
from ui.pages.flash_tab import FlashTab
from ui.pages.serial_tab import SerialPlotTab


class DebugPage(BasePage):
    TAB_FLASH, TAB_SERIAL, TAB_ELF = 0, 1, 2

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        layout.addWidget(title_label("烧录与调试（STM32 / 先楫 HPM）"))
        self.flash = FlashTab(ctx)
        # RTT 复用烧录子页的 OpenOCD / 下载器 / 芯片脚本设置，不再单独填一套
        self.serial = SerialPlotTab(ctx, ocd_args_provider=self.flash.openocd_args)
        self.elf = ElfTab(ctx)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.addTab(wrap_scroll(self.flash), "连接测试与烧录")
        self.tabs.addTab(self.serial, "串口 / RTT 曲线")
        self.tabs.addTab(wrap_scroll(self.elf), "Flash/RAM 与 H7 审计")
        layout.addWidget(self.tabs, stretch=1)

    def shutdown(self) -> None:
        self.serial.disconnect_source()


__all__ = ["DebugPage"]
