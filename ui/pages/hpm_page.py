"""导航页「先楫 HPM 工程」：顶部 sdk_env 选择 + 新建 / 复刻、已有 CMake 工程、老 SES 工程三个子页。"""

from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout

from ui.common import AppContext, BasePage, title_label, wrap_scroll
from ui.pages.hpm.common import HpmSdkBar
from ui.pages.hpm.existing_tab import HpmExistingTab
from ui.pages.hpm.new_project_tab import HpmNewProjectTab
from ui.pages.hpm.ses_tab import HpmSesTab


class HpmPage(BasePage):
    TAB_NEW, TAB_EXISTING, TAB_SES = 0, 1, 2

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        layout.addWidget(title_label("先楫 HPM 工程（VS Code + CMake + Ninja + RISC-V GCC + OpenOCD，替代 SES）"))
        self.sdk_bar = HpmSdkBar(self)
        layout.addWidget(self.sdk_bar)
        self.new = HpmNewProjectTab(ctx)
        self.existing = HpmExistingTab(ctx)
        self.ses = HpmSesTab(ctx)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.addTab(wrap_scroll(self.new), "新建 / 复刻工程")
        self.tabs.addTab(wrap_scroll(self.existing), "已有 CMake 工程")
        self.tabs.addTab(wrap_scroll(self.ses), "老 SES 工程")
        layout.addWidget(self.tabs, stretch=1)
        # 新建完成后，「已有工程」子页预填刚生成的工程，方便以后只更新配置
        self.new.project_created.connect(self.existing.set_project)


__all__ = ["HpmPage"]
