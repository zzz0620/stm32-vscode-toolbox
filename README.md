# STM32 & HPM6750 VS Code Toolbox (V1.5)

面向 STM32 与先楫 HPM6750 等 RISC-V 开发者/机器人战队的桌面配置与迁移工具（Python 3.13 + PySide6），用于在 5 分钟内完成「VS Code + CMake + GCC + Ninja + clangd + OpenOCD + 调试器」开发环境部署、多板 Monorepo 统一配置、旧 Keil 迁移以及 HPM6750 替代 SEGGER Embedded Studio 配置。

> 详细原理与逐页拆解见 [功能说明与技术原理.md](功能说明与技术原理.md)。

## 核心功能（6 栏导航）

1. **环境与硬件体检**
   - 顶部 **5 项环境就绪总览条**（编译链 / 代码补全 / OpenOCD 完整版 / IDE 环境 / 硬件下载器），打开即知能否开工。
   - 自动只读检测 VS Code 路径、`settings.json` / `keybindings.json`、STM32CubeMX、Keil 多实例 (`MDK-ARM` / `C51` / `C251` / `C166`)、`User PATH` 条目数与长度预警及系统代理。
   - 扫描 `User / Machine PATH` 及常见本机工具目录（`arm-none-eabi-gcc`、`arm-none-eabi-gdb`、`cmake`、`ninja`、`openocd`、`clangd`），自动标红缺失 `stm32h7x.cfg` / `scripts` 的裁剪版 OpenOCD 等冲突。
   - 扫描已接入 USB 下载器（`CMSIS-DAP / DAPLink`、`ST-Link`、`J-Link`）与可用串口 `COMx`，支持一键 OpenOCD 硬件握手测试（区分「连上芯片 / 只连上下载器未见芯片 / 未检测到下载器」）。
   - **战队新人环境一键验收单**：一键汇总 5 项就绪、工具链、插件与硬件握手结论，支持一键复制到剪贴板或导出 `.md` 发群核验。

2. **VS Code 插件管理**
   - 顶部实时展示插件健康汇总（全家桶就绪率、冲突数、冗余数、孤儿残留数及可释放体积 MB）。
   - 读取全部已激活插件并对照 `extensions.json` 查出磁盘上的孤儿残留目录（含空清单保护防误删），按嵌入式规则表分类标注，支持勾选批量卸载、一键清理孤儿目录、一键安装 `CMake + clangd + Cortex-Debug` 调试全家桶。

3. **工具链与离线包**
   - 下载表新增「本机状态」列避免重复下载；默认工具根目录自适应非 C 盘（`E:\Tools` / `D:\Tools`，无非 C 盘自动降级 `LOCALAPPDATA\STM32_Tools`），支持代理开关与无 VPN 国内镜像自动回退下载解压。
   - 支持一键前置写入当前用户 `User PATH`（自动备份原值、超 1950 字符长度预警、绝不删除已有路径、绝不修改系统级 `Machine PATH`）。
   - **免 Keil 独立 `.svd` 芯片库**：自动清点本地已有 `.svd`，支持按型号从 `cmsis-svd-data` 拉取。
   - **Keil Pack 镜像离线安装（27 项官方 Pack + 多 Keil 实例探测）**：支持按需“仅下载 `.pack`”或“自动安装配置到选中的 Keil MDK-ARM”，也支持导入本地 `.pack`。

4. **体感配置、快捷键与战队预设**
   - 11 项全局 `settings.json` 配置均标明“带来什么体感提升”与实时状态，右侧提供**应用前变更预览**，严格保留原有无关字段（如 `claudeCode.*`）。
   - **v1.5 新增**：移除全局 `--compile-commands-dir`（兼容多板 Monorepo 自治）、隐藏 CMake 底栏易误触执行 `.elf` 的运行(`▶`)/调试按钮、`editor.inlayHints.enabled: "offUnlessPressed"`（按住 `Ctrl+Alt` 才显示灰底形参提示）、统一写入 `embedded.*` 本机路径变量支持团队零硬编码共享。
   - 一键绑定 Keil 肌肉记忆快捷键 `F7`（编译）/`F8`（编译并烧录，支持纯注释 `keybindings.json` 与冲突保护）；支持导入/导出 `.json` 战队预设。

5. **工程配置、内存审计、烧录急救与多平台迁移（全部 5 个子页支持上下滚动）**
   - **CubeMX CMake 配置**：
     - 括号深度安全注入业务 `.c/.h` 到根目录 `CMakeLists.txt`、生成 `.clangd` 与清爽无回显单行绿/红摘要 `tasks.json` / `launch.json`（含 `liveWatch`、`FreeRTOS` 线程视图、`SEGGER RTT`）；
     - **多板 Monorepo 追加合并模式**：填写上级总仓根目录后按板子前缀幂等追加到总仓 `.vscode/`（保留原 `compounds`/`inputs`），多板共存时自动把 `cmake.sourceDirectory` 升级为数组；
     - **团队可共享模式（零盘符硬编码）**：仓库内输出 `${config:cortex-debug.openocdPath}`、`${config:embedded.svdDir}/<chip>.svd` 等占位符；
     - **一键试编 + `clangd --check` 零红线验收** & **平级共享库（如 `robofusionlib`）`.clangd` 上下文一键切换**。
   - **Flash/RAM 占用与 H7 审计（兼容 ARM & RISC-V `.elf`）**：各存储区占用率进度条 + **Top 25 大符号排行**（支持全部 / 仅 RAM / 仅 FLASH 精确筛选与导出 `.md`）+ H7 `.ram_d2` 一键补入与 DTCMRAM DMA 风险审计。
   - **独立固件一键烧录与芯片急救**：支持直接拖拽或选择 `.elf/.hex/.bin` 烧录（STM32 & HPM），提供 `Connect Under Reset`、芯片信息读取与 `Mass Erase` 全片擦除救砖。
   - **先楫 HPM6750 等 RISC-V VS Code 配置（替代 SES）**：
     - 新 CMake 工程：多套 `sdk_env` 探测与工程级隔离配置；
     - 老 SES `.emProject` 方案 1：支持展开 `$(ProjectDir)`/`$(StudioDir)`、跳过排除节点、区分 `.c`/`.cpp` 生成 `compile_commands.json` + 极简 `.clangd`，支持 Monorepo 合并、零硬编码团队模式与一键试编验收。
   - **旧 Keil `.uvprojx` 迁移**：模式 A（零侵入 `.clangd`）与模式 B（迁入 CubeMX CMake）；新增 **Keil → GCC 14 兼容体检**（行号级扫描 `stdint` 冲突、`__packed`、`arm_math.h`、`RVDS` 残留）与 **本机 `ARM.CMSIS-DSP` 源码一键编 `.a` 并自动链接**。

6. **备份回滚与实时日志**
   - 每次修改配置前（含首次新建文件，记录 `existed=False`）均生成带防撞后缀的时间戳快照，支持一键还原（只读程序目录自动回退至 `%LOCALAPPDATA%\STM32_VSCode_Toolbox\backups`）。
   - 底部常驻可折叠纯文本实时日志；全部耗时任务放后台 `QThread` 执行并带按钮防重入与关窗安全提示。

## 安全边界

- 绝不修改系统级 `HKLM` 注册表与 `Machine PATH`（系统代理与 PATH 现状均为只读查询；User PATH 更新仅通过 `.NET Environment.SetEnvironmentVariable(..., 'User')` 写入当前用户环境并在写入前自动快照备份）。
- `settings.json` / `keybindings.json` 采用 JSONC 容错解析与原子替换，修改前强制快照备份。

## 目录结构

```text
├── main.py                      # 程序启动入口
├── core/
│   ├── backup.py                # 快照备份/回滚 + JSONC 容错读写
│   ├── env_scanner.py           # 工具/PATH冲突/USB下载器/COM口扫描 + OpenOCD握手 + 新人验收单
│   ├── extensions.py            # VS Code 插件分类/孤儿检测/装卸
│   ├── downloader.py            # 代理/镜像下载工具链 + User PATH + SVD + Keil Pack离线安装
│   ├── vscode_config.py         # 11项体感配置 + F7/F8快捷键 + 战队预设导入导出
│   ├── project_migrator.py      # CMake注入 + Monorepo合并 + 兼容体检/DSP编库 + 试编验收 + ELF审计 + 烧录急救 + .uvprojx迁移
│   └── hpm_support.py           # 先楫 HPM6750 sdk_env 探测与老 SES .emProject 方案 1 接管
├── ui/
│   └── main_window.py           # PySide6 极简工程灰白风主界面（6栏导航 + 可滚动子页）
├── tests/
│   └── test_core.py             # 跨机隔离 + 本机只读非破坏性自动化测试
├── dist/启动工具箱.bat           # 智能一键启动脚本（探活 PySide6 优先跑源码，否则自动回退最新 .exe）
├── build_exe.ps1                # PyInstaller 单文件打包脚本
├── 功能说明与技术原理.md          # 逐页功能与底层技术原理解析
└── requirements.txt
```

## 快速启动与测试

```powershell
# 1. 安装依赖（需 Python 3.11+）
python -m pip install -r requirements.txt

# 2. 启动图形界面（或直接双击 dist\启动工具箱.bat）
python main.py

# 3. 运行非破坏性自动化测试
python -m unittest tests/test_core.py -v

# 4. 打包单文件 .exe（可选）
.\build_exe.ps1 -OutputName STM32_VSCode_Toolbox_v1.5.0
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
