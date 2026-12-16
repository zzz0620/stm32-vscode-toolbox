"""第 5 页：工程配置、内存审计、烧录急救与多平台迁移（5 个可滚动子页）。"""

from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout

from ui.common import AppContext, BasePage, title_label, wrap_scroll
from ui.pages.cmake_tab import CMakeTab
from ui.pages.elf_tab import ElfTab
from ui.pages.flash_tab import FlashTab
from ui.pages.hpm_tab import HpmTab
from ui.pages.keil_tab import KeilTab


class ProjectPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        layout.addWidget(title_label("工程配置、内存审计、烧录急救与多平台迁移 (STM32 / HPM)"))
        self.cmake = CMakeTab(ctx)
        self.elf = ElfTab(ctx)
        self.flash = FlashTab(ctx)
        self.hpm = HpmTab(ctx)
        self.keil = KeilTab(ctx)
        tabs = QTabWidget()
        tabs.setUsesScrollButtons(True)
        tabs.addTab(wrap_scroll(self.cmake), "CubeMX CMake 配置")
        tabs.addTab(wrap_scroll(self.elf), "Flash/RAM 与 H7 审计")
        tabs.addTab(wrap_scroll(self.flash), "固件烧录与急救")
        tabs.addTab(wrap_scroll(self.hpm), "先楫 HPM (替代 SES)")
        tabs.addTab(wrap_scroll(self.keil), "旧 Keil 迁移")
        layout.addWidget(tabs, stretch=1)


__all__ = ["ProjectPage"]
