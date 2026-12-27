"""导航页「工具链与离线包」：工具链下载、User PATH 前置、独立 SVD 与 Keil Pack 离线包。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.downloader import (
    KEIL_PACK_CATEGORIES,
    KEIL_PACK_REPOS,
    SVD_CATALOG,
    TOOLCHAIN_CATALOG,
    download_and_install_keil_pack,
    download_and_install_tool,
    download_svd_file,
    install_keil_pack_to_keil,
    prepend_dirs_to_user_path,
    refresh_process_path,
)
from core.env_scanner import (
    EnvironmentReport,
    KeilInstallation,
    detect_keil_installations,
    inspect_keil_directory,
    list_installed_keil_packs,
    list_local_svd_files,
)
from ui.common import AppContext, BasePage, button_row, group, hint_label, make_table, set_status_item, title_label, wrap_scroll

_KEY_TO_TOOL = {"openocd": "openocd", "clangd": "clangd", "ninja": "ninja", "cmake": "cmake", "arm-gcc": "arm-none-eabi-gcc"}


def _find_tool_bin(sub: Path, exe: str, max_depth: int = 4) -> str:
    """限深查找工具可执行文件所在目录（不对整个工具链目录做 rglob）。"""
    pattern = exe
    for _ in range(max_depth):
        hits = sorted(sub.glob(pattern))
        if hits:
            return str(hits[0].parent.resolve())
        pattern = "*/" + pattern
    return ""


class DownloaderPage(BasePage):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        outer.addWidget(wrap_scroll(body))
        layout = QVBoxLayout(body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)
        layout.addWidget(title_label("工具链下载、User PATH 前置与离线包管理"))

        cfg_box = group("安装目录与网络代理")
        grid = QGridLayout(cfg_box)
        self.ed_root = QLineEdit(str(self.state.install_root()))
        self.ed_root.editingFinished.connect(self._commit_root)
        btn_root = QPushButton("选择目录...")
        btn_root.clicked.connect(self._browse_root)
        self.chk_proxy = QCheckBox("启用代理")
        self.chk_proxy.toggled.connect(lambda v: self.state.update_download(proxy_enabled=v))
        self.ed_proxy = QLineEdit()
        self.ed_proxy.setPlaceholderText("例如 http://127.0.0.1:7890（留空或取消勾选则直连）")
        self.ed_proxy.editingFinished.connect(lambda: self.state.update_download(proxy_url=self.ed_proxy.text().strip()))
        grid.addWidget(QLabel("安装根目录："), 0, 0)
        grid.addWidget(self.ed_root, 0, 1)
        grid.addWidget(btn_root, 0, 2)
        grid.addWidget(self.chk_proxy, 1, 0)
        grid.addWidget(self.ed_proxy, 1, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(cfg_box)

        tc_box = group("核心工具链下载解压（SHA256 校验通过后才替换旧版本）")
        tl = QVBoxLayout(tc_box)
        self.tbl = make_table(["选择", "工具名称", "本机状态", "版本策略", "说明"], stretch_cols=(4,), min_height=220)
        self.tbl.setRowCount(len(TOOLCHAIN_CATALOG))
        for row, spec in enumerate(TOOLCHAIN_CATALOG):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.tbl.setItem(row, 0, chk)
            self.tbl.setItem(row, 1, QTableWidgetItem(spec.display_name))
            self.tbl.setItem(row, 2, QTableWidgetItem("待体检"))
            self.tbl.setItem(row, 3, QTableWidgetItem(spec.version))
            self.tbl.setItem(row, 4, QTableWidgetItem(spec.description))
        tl.addWidget(self.tbl)

        self.btn_dl = QPushButton("下载并解压勾选工具")
        self.btn_dl.setObjectName("PrimaryBtn")
        self.btn_dl.clicked.connect(self._download_tools)
        self.btn_cancel_dl = QPushButton("取消下载")
        self.btn_cancel_dl.setEnabled(False)
        self.btn_cancel_dl.clicked.connect(lambda: self.runner.cancel("download"))
        self.btn_path = QPushButton("前置写入 User PATH（自动备份）")
        self.btn_path.clicked.connect(self._prepend_path)
        tl.addWidget(button_row(self.btn_dl, self.btn_cancel_dl, self.btn_path))
        tl.addWidget(
            hint_label(
                "前置写入：让新开的终端和 VS Code 优先找到这里安装的工具。写入前快照备份原值（含注册表值类型），"
                "保留 %USERPROFILE% 等变量写法，不删除旧条目，不修改系统 Machine PATH。"
            )
        )
        self.progress = QProgressBar()
        self.lbl_speed = QLabel("就绪")
        self.lbl_speed.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        tl.addWidget(self.progress)
        tl.addWidget(self.lbl_speed)
        layout.addWidget(tc_box)

        svd_box = group("免 Keil 独立 .svd 芯片寄存器库（cmsis-svd-data）")
        sf = QFormLayout(svd_box)
        sf.addRow(hint_label("用途：纯 VS Code 调试时查看外设寄存器位域（1~4 MB），无需安装 Keil。", "HintBlue"))
        self.cb_svd = QComboBox()
        self.cb_svd.setEditable(True)
        self.cb_svd.addItems(list(SVD_CATALOG.keys()))
        self.btn_svd = QPushButton("拉取 .svd 到 <根目录>\\svd\\")
        self.btn_svd.setObjectName("PrimaryBtn")
        self.btn_svd.clicked.connect(self._download_svd)
        self.lbl_svd = hint_label("支持手输或下拉选择芯片型号。")
        self.lbl_local_svds = hint_label("本机独立 SVD 目录：待扫描")
        sf.addRow("芯片型号：", self.cb_svd)
        sf.addRow("", button_row(self.btn_svd))
        sf.addRow("当前状态：", self.lbl_svd)
        sf.addRow("已有清点：", self.lbl_local_svds)
        layout.addWidget(svd_box)

        pack_box = group(f"Keil Pack 离线包（共 {len(KEIL_PACK_REPOS)} 项，仅 Keil MDK-ARM 用户需要）")
        pf = QFormLayout(pack_box)
        self.cb_pack_cat = QComboBox()
        self.cb_pack_cat.addItems(KEIL_PACK_CATEGORIES)
        self.cb_pack_cat.currentTextChanged.connect(self._filter_packs)
        self.cb_pack = QComboBox()
        self.cb_keil = QComboBox()
        self.cb_keil.currentIndexChanged.connect(self._on_keil_changed)
        btn_rescan_keil = QPushButton("重新探测")
        btn_rescan_keil.clicked.connect(self._rescan_keil)
        btn_keil_dir = QPushButton("选目录...")
        btn_keil_dir.clicked.connect(self._browse_keil)
        self.lbl_keil = hint_label("待探测本机 Keil 实例...")
        self.lbl_packs = hint_label("已安装 Pack 清点：待检测")
        self.chk_to_keil = QCheckBox("下载完成后安装到上方选中的 Keil MDK-ARM（不勾选则只下载 .pack）")
        self.chk_to_keil.setChecked(False)
        self.btn_pack = QPushButton("下载 Pack")
        self.btn_pack.setObjectName("PrimaryBtn")
        self.btn_pack.clicked.connect(self._download_pack)
        self.btn_local_pack = QPushButton("将本地 .pack 安装到所选 Keil...")
        self.btn_local_pack.clicked.connect(self._install_local_pack)
        pf.addRow("分类：", self.cb_pack_cat)
        pf.addRow("Pack：", self.cb_pack)
        pf.addRow("目标 Keil 实例：", self.cb_keil)
        pf.addRow("", button_row(btn_rescan_keil, btn_keil_dir))
        pf.addRow("实例详情：", self.lbl_keil)
        pf.addRow("已装 Pack：", self.lbl_packs)
        pf.addRow("", self.chk_to_keil)
        pf.addRow("", button_row(self.btn_pack, self.btn_local_pack))
        layout.addWidget(pack_box)
        layout.addStretch()

        self._filter_packs("全部")
        self._populate_keil()
        self.state.keil_changed.connect(self._populate_keil)
        self.state.env_report_changed.connect(self._refresh_tool_status)
        self.state.download_settings_changed.connect(self._sync_download_widgets)
        self._net_widgets = [self.btn_dl, self.btn_svd, self.btn_pack]

    # ------------------------------------------------------------------
    def on_show(self) -> None:
        self._refresh_local_svds()

    def _sync_download_widgets(self) -> None:
        d = self.state.download
        if self.ed_root.text().strip() != d.install_root:
            self.ed_root.setText(d.install_root)
        self.chk_proxy.blockSignals(True)
        self.chk_proxy.setChecked(d.proxy_enabled)
        self.chk_proxy.blockSignals(False)
        if self.ed_proxy.text().strip() != d.proxy_url:
            self.ed_proxy.setText(d.proxy_url)

    def _commit_root(self) -> None:
        self.state.update_download(install_root=self.ed_root.text().strip())
        self._refresh_local_svds()

    def _browse_root(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择工具安装根目录", self.dialog_dir(self.ed_root.text().strip()))
        if chosen:
            self.ed_root.setText(chosen)
            self._commit_root()

    def _refresh_tool_status(self, report: EnvironmentReport) -> None:
        tool_map = {t.name: t for t in report.tools}
        for row, spec in enumerate(TOOLCHAIN_CATALOG):
            if spec.key == "hpm-sdk-env":
                if report.hpm_sdks:
                    it = QTableWidgetItem(f"已装 {len(report.hpm_sdks)} 套 (最新 v{report.hpm_sdks[0].version or '?'})")
                    set_status_item(it, "ok")
                else:
                    it = QTableWidgetItem("未安装")
                    set_status_item(it, "missing")
                self.tbl.setItem(row, 2, it)
                continue
            t = tool_map.get(_KEY_TO_TOOL.get(spec.key, spec.key))
            if t is None or not t.found:
                it = QTableWidgetItem("未安装")
                set_status_item(it, "missing")
            elif t.status == "conflict":
                good = any(c.status == "ok" for c in t.candidates)
                it = QTableWidgetItem("已有完整版(PATH冲突)" if good else "裁剪版/异常")
                set_status_item(it, "conflict")
            elif t.status == "warning":
                it = QTableWidgetItem(f"已装({t.version})·未加PATH")
                set_status_item(it, "warning")
            else:
                it = QTableWidgetItem(f"已就绪 ({t.version})")
                set_status_item(it, "ok")
            self.tbl.setItem(row, 2, it)
        self._refresh_local_svds()

    def _refresh_local_svds(self) -> None:
        svd_dir = self.state.install_root() / "svd"
        svds = list_local_svd_files(svd_dir)
        if svds:
            preview = ", ".join(svds[:6]) + (f" 等共 {len(svds)} 个" if len(svds) > 6 else f"（共 {len(svds)} 个）")
            self.lbl_local_svds.setText(f"{svd_dir}：{preview}")
        else:
            self.lbl_local_svds.setText(f"{svd_dir} 暂无独立 .svd 文件")

    def _on_progress(self, done: int, total: int, speed: str) -> None:
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(min(int(done * 100 / total), 100))
            self.lbl_speed.setText(f"{done / 1048576:.1f}/{total / 1048576:.1f} MB ({speed})")
        else:
            self.progress.setRange(0, 0)
            self.lbl_speed.setText(f"{done / 1048576:.1f} MB ({speed})")

    def _reset_progress(self, text: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if text.endswith("完成") else 0)
        self.lbl_speed.setText(text)
        self.btn_cancel_dl.setEnabled(False)

    def _start_download(self, desc: str, fn, on_done) -> None:
        started = self.run_task(
            "download",
            desc,
            fn,
            on_done,
            self._net_widgets,
            on_progress=self._on_progress,
            on_finally=lambda: self.btn_cancel_dl.setEnabled(False),
        )
        if started:
            self.btn_cancel_dl.setEnabled(True)
            self.progress.setValue(0)

    # ------------------------------------------------------------------
    def _download_tools(self) -> None:
        specs = [s for row, s in enumerate(TOOLCHAIN_CATALOG) if (it := self.tbl.item(row, 0)) and it.checkState() == Qt.CheckState.Checked]
        if not specs:
            self.info("提示", "请先勾选要下载的工具链。")
            return
        self._commit_root()
        root = str(self.state.install_root())
        proxy = self.state.download.effective_proxy

        def _task(c) -> dict[str, str]:
            installed: dict[str, str] = {}
            for spec in specs:
                c.check_cancel()
                installed[spec.key] = str(
                    download_and_install_tool(spec, root, proxy_url=proxy, progress_cb=c.progress, log_cb=c.log, cancel=c.cancel)
                )
            return installed

        def _done(installed: dict[str, str]) -> None:
            self.state.installed_tool_bins.update(installed)
            self._reset_progress("下载解压完成")
            self.info("安装完成", "已完成以下工具解压（可点击「前置写入 User PATH」）：\n" + "\n".join(f"{k}: {v}" for k, v in installed.items()))

        self._start_download(f"下载工具链 ({len(specs)} 项)", _task, _done)

    def _prepend_path(self) -> None:
        report = self.state.env_report
        if report is not None and report.user_path_error:
            self.warn("已禁用", f"{report.user_path_error}\n为避免覆盖原值，当前不允许写入 User PATH。")
            return
        dirs = list(self.state.installed_tool_bins.values())
        if not dirs:
            root = self.state.install_root()
            for spec in TOOLCHAIN_CATALOG:
                sub = root / spec.target_subdir
                if sub.is_dir():
                    found = _find_tool_bin(sub, spec.expected_exe)
                    if found:
                        dirs.append(found)
        if not dirs:
            self.info("提示", f"在 {self.state.install_root()} 下未发现可前置的工具目录，请先下载工具或确认根目录。")
            return
        if not self.ask(
            "确认前置写入当前用户 User PATH",
            "将自动备份现有 User PATH，并把以下目录前置（不删除原有路径，不修改 Machine PATH）：\n\n" + "\n".join(dirs),
        ):
            return

        def _done(res: tuple[str, str]) -> None:
            snap_id, _ = res
            refresh_process_path(dirs)
            self.files_changed()
            self.log(f"User PATH 前置写入完成（快照 {snap_id}）。新开的终端 / VS Code 窗口生效。")
            self.info("成功", f"已前置写入 User PATH，并保存快照 {snap_id}。\n已打开的 VS Code 需要完全退出后重开才会读取新 PATH。")

        self.run_task("user_path", "前置写入当前用户 User PATH", lambda c: prepend_dirs_to_user_path(dirs, self.backup_mgr), _done, [self.btn_path])

    def _download_svd(self) -> None:
        chip = self.cb_svd.currentText().strip()
        if not chip:
            return
        self._commit_root()
        root = str(self.state.install_root())
        proxy = self.state.download.effective_proxy

        def _done(dest: Path) -> None:
            self._reset_progress("SVD 下载完成")
            self.lbl_svd.setText(f"已保存：{dest}")
            self.state.svd_downloaded.emit(str(dest))
            self.state.fill_paths_if_empty(default_svd=str(dest))
            self._refresh_local_svds()

        self._start_download(
            f"下载 {chip} SVD 寄存器定义",
            lambda c: download_svd_file(chip, root, proxy_url=proxy, progress_cb=c.progress, log_cb=c.log, cancel=c.cancel),
            _done,
        )

    # ------------------------------------------------------------------
    def _filter_packs(self, category: str) -> None:
        self.cb_pack.clear()
        for key, meta in KEIL_PACK_REPOS.items():
            if category == "全部" or meta.get("category") == category:
                self.cb_pack.addItem(f"{key} — {meta.get('desc', '')}", userData=key)

    def _populate_keil(self) -> None:
        items = self.state.keil_installations
        self.cb_keil.blockSignals(True)
        self.cb_keil.clear()
        if not items:
            self.cb_keil.addItem("未探测到本机 Keil（可只下载 .pack 或手动选目录）", userData=None)
        for inst in items:
            self.cb_keil.addItem(inst.display_label, userData=inst)
        self.cb_keil.blockSignals(False)
        self._on_keil_changed(self.cb_keil.currentIndex())

    def _selected_keil(self) -> KeilInstallation | None:
        data = self.cb_keil.currentData()
        return data if isinstance(data, KeilInstallation) else None

    def _on_keil_changed(self, _idx: int) -> None:
        inst = self._selected_keil()
        if inst is None:
            self.lbl_keil.setStyleSheet("color: #57606A;")
            self.lbl_keil.setText("未选中 Keil 实例：可只下载 .pack，或点「选目录...」指定 MDK-ARM。")
            self.lbl_packs.setText("未选中 Keil 实例")
            return
        if not inst.supports_arm_pack:
            self.lbl_keil.setStyleSheet("color: #CF222E;")
            self.lbl_keil.setText(f"{inst.product_type} ({inst.root_dir}) 仅用于 8051/251/166，不支持安装 ARM CMSIS .pack。")
            self.lbl_packs.setText("非 ARM 工具链，无 CMSIS Packs 目录")
            return
        self.lbl_keil.setStyleSheet("color: #1A7F37;")
        installer = inst.cpackget_exe or inst.pack_unzip_exe or "未检测到 cpackget/PackUnzip（需手动双击导入）"
        self.lbl_keil.setText(f"Packs 目录：{inst.rte_path} | 安装器：{installer}")
        rte = inst.rte_path

        def _done(installed: list[str]) -> None:
            if self._selected_keil() is not inst:
                return
            if installed:
                preview = "；".join(installed[:6]) + (f" 等共 {len(installed)} 个" if len(installed) > 6 else "")
                self.lbl_packs.setText(f"共 {len(installed)} 个：{preview}")
            else:
                self.lbl_packs.setText("该 Packs 目录暂未检测到已安装的 CMSIS Pack")

        self.lbl_packs.setText("正在清点...")
        self.run_task("keil_packs", "清点 Keil 已装 Pack", lambda c: list_installed_keil_packs(rte), _done)

    def _rescan_keil(self) -> None:
        def _done(items: list[KeilInstallation]) -> None:
            self.state.set_keil_installations(items)
            self.log(f"Keil 多实例探测完成：共发现 {len(items)} 个实例。")

        self.run_task("keil_scan", "探测本机所有 Keil 实例", lambda c: detect_keil_installations(), _done)

    def _browse_keil(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择 Keil 安装根目录（含 TOOLS.INI / UV4）", self.dialog_dir())
        if not chosen:
            return
        found = inspect_keil_directory(chosen, source="Manual")
        if not found:
            self.warn("未识别到 Keil", f"在 {chosen} 中未找到 TOOLS.INI / ARM / C51 / C251 目录结构。")
            return
        keys = {(x.root_dir.lower(), x.product_type) for x in self.state.keil_installations}
        merged = [i for i in found if (i.root_dir.lower(), i.product_type) not in keys] + list(self.state.keil_installations)
        self.state.set_keil_installations(merged)
        self.log(f"已手动添加 Keil 目录：{chosen}（识别 {len(found)} 个产品）")

    def _download_pack(self) -> None:
        family = self.cb_pack.currentData()
        if not family:
            return
        to_keil = self.chk_to_keil.isChecked()
        inst = self._selected_keil()
        if to_keil and (inst is None or not inst.supports_arm_pack):
            self.warn("未选中 Keil MDK-ARM", "已勾选「安装到 Keil」，但当前没有选中可用的 MDK-ARM 实例。\n请先探测或选目录，或取消勾选只下载 .pack。")
            return
        if to_keil and not self.ask("确认安装到 Keil", f"下载完成后会调用 {inst.cpackget_exe or inst.pack_unzip_exe or '安装器'} 把 {family} 装入：\n{inst.rte_path}\n继续？"):
            return
        self._commit_root()
        root = str(self.state.install_root())
        proxy = self.state.download.effective_proxy

        def _done(res) -> None:
            pack_path, msg = res
            self._reset_progress("Pack 下载完成")
            self.info("Keil Pack 完成", f"包路径：{pack_path}\n\n{msg}")
            if to_keil:
                self._on_keil_changed(self.cb_keil.currentIndex())

        self._start_download(
            f"下载并安装 {family} 到 Keil" if to_keil else f"下载离线包 {family}",
            lambda c: download_and_install_keil_pack(
                family, root, proxy_url=proxy, progress_cb=c.progress, log_cb=c.log, install_to_keil=to_keil, keil_install=inst, cancel=c.cancel
            ),
            _done,
        )

    def _install_local_pack(self) -> None:
        inst = self._selected_keil()
        if inst is None or not inst.supports_arm_pack:
            self.warn("提示", "请先选择一个支持 ARM Pack 的 Keil MDK-ARM 实例。")
            return
        start = self.dialog_dir(str(self.state.install_root() / "packs"))
        pack_file, _ = QFileDialog.getOpenFileName(self, "选择本地 .pack 离线包", start, "CMSIS Pack (*.pack)")
        if not pack_file:
            return
        self.run_task(
            "keil_install",
            f"将 {Path(pack_file).name} 安装到 Keil",
            lambda c: install_keil_pack_to_keil(pack_file, keil_install=inst, log_cb=c.log, cancel=c.cancel),
            lambda msg: self.info("安装到 Keil 完成", f"目标 Keil：{inst.display_label}\n\n{msg}"),
            [self.btn_local_pack],
        )


__all__ = ["DownloaderPage"]
