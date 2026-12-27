"""导航页「STM32 工程」：CubeMX CMake 工程配置与旧 Keil 工程迁移。"""

from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout

from ui.common import AppContext, BasePage, title_label, wrap_scroll
from ui.pages.cmake_tab import CMakeTab
from ui.pages.keil_tab import KeilTab


class Stm32Page(BasePage):
    TAB_CMAKE, TAB_KEIL = 0, 1

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        layout.addWidget(title_label("STM32 工程：CubeMX CMake 配置与 Keil 迁移"))
        self.cmake = CMakeTab(ctx)
        self.keil = KeilTab(ctx)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.addTab(wrap_scroll(self.cmake), "CubeMX CMake 配置")
        self.tabs.addTab(wrap_scroll(self.keil), "旧 Keil 迁移")
        layout.addWidget(self.tabs, stretch=1)


__all__ = ["Stm32Page"]
