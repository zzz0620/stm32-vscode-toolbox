# STM32 & HPM6750 VS Code Toolbox (V1.4)

面向 STM32 与先楫 HPM6750 等 RISC-V 开发者/机器人战队的桌面配置与迁移工具（Python 3.13 + PySide6），用于在 5 分钟内完成「VS Code + CMake + GCC + Ninja + clangd + OpenOCD + 调试器」开发环境部署、旧 Keil 迁移以及 HPM6750 替代 SEGGER Embedded Studio 配置。

## 核心功能（6 栏导航）

1. **环境与硬件体检**
   - 顶部 **5 项环境就绪总览条**（编译链 / 代码补全 / OpenOCD 完整版 / IDE 环境 / 硬件下载器），打开即知能否开工。
   - 自动只读检测 VS Code 路径、`settings.json` / `keybindings.json`、STM32CubeMX、Keil 多实例 (`MDK-ARM` / `C51` / `C251` / `C166`)、`User PATH` 条目数与长度预警及系统代理。
   - 扫描 `User / Machine PATH` 及本地核心工具（`arm-none-eabi-gcc`、`arm-none-eabi-gdb`、`cmake`、`ninja`、`openocd`、`clangd`），自动标红缺失 `stm32h7x.cfg` / `scripts` 的裁剪版 OpenOCD 等 PATH 冲突。
   - 扫描已接入 USB 下载器（`CMSIS-DAP / DAPLink`、`ST-Link`、`J-Link`）与可用串口 `COMx`，支持一键 OpenOCD 硬件握手测试（区分「连上芯片 / 只连上下载器未见芯片 / 未检测到下载器」）。

2. **VS Code 插件管理**
   - 顶部实时展示插件健康汇总（全家桶就绪率、冲突数、冗余数、孤儿残留数及可释放体积 MB）与操作效果说明。
   - 读取全部已激活插件并对照 `extensions.json` 查出磁盘上的孤儿残留目录，按嵌入式规则表分类标注，支持勾选批量卸载、一键清理孤儿目录、一键安装 `CMake + clangd + Cortex-Debug` 调试全家桶。

3. **工具链与离线包**
   - 下载表新增「本机状态」列避免重复下载；自定义安装根目录（默认 `E:\Tools\`，不硬编码 C 盘），支持代理开关与无 VPN 国内镜像自动回退下载解压工具链。
   - 支持一键前置写入当前用户 `User PATH`（自动备份原值、绝不删除已有路径、绝不修改 `Machine PATH`）。
   - **免 Keil 独立 `.svd` 芯片库**：明确标注“纯 VS Code 调试看外设寄存器用”，自动清点本地已有 `.svd`，支持按型号从 `cmsis-svd-data` 拉取。
   - **Keil Pack 镜像离线安装（27 项官方 Pack + 多 Keil 实例探测）**：明确标注“仅 Keil MDK-ARM 使用”，自动清点所选 Keil 已安装 Pack 清单与版本，支持按需“仅下载 `.pack`”或“自动安装配置到选中的 Keil MDK-ARM”，也支持将本地 `.pack` 一键导入。

4. **体感配置、快捷键与战队预设**
   - 每项配置均标明**“改了什么 → 带来什么体感提升”**及当前实时状态（`[已生效]` / `[未配置]` / `[待更新]`），右侧提供**「应用前变更预览」**并显式标明原无关字段（如 `claudeCode.*`）安全保留。
   - 一键绑定 Keil 肌肉记忆快捷键到 `keybindings.json`：`F7` 编译、`F8` 编译并烧录（实时展示当前绑定状态，不覆盖冲突绑定）；支持导出 / 导入 `.json` 战队标准预设。

5. **工程配置、内存审计、烧录急救与多平台迁移 (STM32 / HPM6750)**
   - **CubeMX CMake 一键配置**：内置 **工程 6 项健康状态体检**；自动识别 **FreeRTOS** 与 **SEGGER RTT** 并支持一键在 `launch.json` 开启 `"rtos": "FreeRTOS"` 线程/栈水位视图与 `rttConfig` 高速日志；自动扫描 `User/` 写入 `CMakeLists.txt`、生成 `.clangd`（含 `Drivers/.*` 假报错屏蔽）与 `.vscode/tasks.json` / `launch.json`（含 `liveWatch` + SVD）。
   - **Flash/RAM 占用与 H7 审计（兼容 ARM & RISC-V `.elf`）**：展示 `FLASH / DTCMRAM / AXI_SRAM / RAM_D2 / RAM_D3` 各区占用率进度条 + **Top 25 最大函数/全局变量排行**；附 H7 `.ram_d2` 一键补入与 DTCMRAM DMA 风险审计。
   - **独立固件一键烧录与芯片急救**：支持 STM32 与 HPM 双平台直接烧录 `.elf` / `.hex` / `.bin`，提供 **Connect Under Reset（复位连接探测）**、**全片擦除救砖（Mass Erase）** 与 **读取芯片 Flash/ID 信息**。
   - **先楫 HPM6750 等 RISC-V VS Code 配置（替代 SES）**：
     - 新 CMake 工程：自动探测并自由切换多套 `sdk_env`（支持在页 3 直接下载官方 `hpmicro/sdk_env` 至 `E:\Tools\hpm_sdk_env`），一键生成工程级独立 `.vscode/settings.json` / `.clangd` / `tasks.json` / `launch.json`（CDT GDB + 先楫 OpenOCD）；
     - 老 SES `.emProject` 工程（方案 1 零红线接管）：解析 `.emProject` XML 提取全部源码、头文件、宏与本机 SES 标准库，一键生成本机 `compile_commands.json`（自动追加 `.gitignore` 不污染 Git）与 11 行通用 `.clangd`，彻底消除假红线。
   - **旧 Keil `.uvprojx` 解析与迁移**：清晰对比模式 A（零侵入 `.clangd`）与模式 B（迁入 CubeMX CMake，不硬转 `.sct` 与启动汇编）。

6. **备份回滚与实时日志**
   - 每次修改 `settings.json`、`keybindings.json`、`User PATH`、工程配置文件前均在 `backups/` 生成时间戳快照，支持一键还原。
   - 底部常驻可折叠纯文本实时日志，所有耗时操作均在 `QThread` 后台运行。

## 安全边界

- 绝不修改系统级 `Machine PATH`，绝不直接写入 Windows 注册表（仅只读查询系统代理与 PATH 现状）。
- `settings.json` / `keybindings.json` 采用 JSONC 容错解析与原子替换，修改前强制快照备份。

## 目录结构

```text
├── main.py                  # 程序启动入口
├── core/
│   ├── backup.py            # 快照备份/回滚 + JSONC 容错读写
│   ├── env_scanner.py       # 工具/PATH冲突/USB下载器/COM口扫描 + OpenOCD握手
│   ├── extensions.py        # VS Code 插件分类/孤儿检测/装卸
│   ├── downloader.py        # 代理下载工具链 + User PATH + SVD + Keil Pack离线安装
│   ├── vscode_config.py     # 体感配置 + F7/F8快捷键 + 战队预设导入导出
│   ├── project_migrator.py  # CMake注入 + FreeRTOS/RTT + ELF内存Top25 + 烧录急救 + .uvprojx迁移
│   └── hpm_support.py       # 先楫 HPM6750 等 RISC-V sdk_env 探测与 VS Code 替代 SES 配置
├── ui/
│   └── main_window.py       # PySide6 极简工程风主界面
├── tests/
│   └── test_core.py         # 非破坏性自动化测试
├── build_exe.ps1            # PyInstaller 单文件打包脚本
└── requirements.txt
```

## 快速启动与测试

```powershell
# 1. 安装依赖（需 Python 3.11+）
python -m pip install -r requirements.txt

# 2. 启动图形界面
python main.py

# 3. 运行非破坏性自动化测试
python -m unittest tests/test_core.py -v

# 4. 打包单文件 .exe（可选）
.\build_exe.ps1 -InstallPyInstaller
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
