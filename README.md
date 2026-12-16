# STM32 VS Code Toolbox (V1.1)

面向 STM32 开发者与机器人战队的桌面配置与迁移工具（Python 3.13 + PySide6），用于在 5 分钟内完成「VS Code + CMake + Arm GNU GCC + Ninja + clangd + OpenOCD + Cortex-Debug」开发环境部署及旧 Keil 工程迁移。

## 核心功能（6 栏导航）

1. **环境与硬件体检**
   - 自动只读检测 VS Code 路径、`settings.json` / `keybindings.json`、Keil MDK-ARM (`cpackget.exe` 与 Packs 目录) 及系统代理。
   - 扫描 `User / Machine PATH` 及本地核心工具（`arm-none-eabi-gcc`、`arm-none-eabi-gdb`、`cmake`、`ninja`、`openocd`、`clangd`），自动标红缺失 `stm32h7x.cfg` / `scripts` 的裁剪版 OpenOCD 等 PATH 冲突。
   - 扫描已接入 USB 下载器（`CMSIS-DAP / DAPLink`、`ST-Link`、`J-Link`）与可用串口 `COMx`，支持一键 OpenOCD 硬件握手测试（区分「连上芯片 / 只连上下载器未见芯片 / 未检测到下载器」）。

2. **VS Code 插件管理**
   - 读取全部已激活插件并对照 `extensions.json` 查出磁盘上的孤儿残留目录。
   - 按嵌入式规则表自动分类标注（推荐保留 / 与 `clangd` 冲突 / 重复冗余 / 孤儿目录），支持勾选批量卸载、一键清理孤儿目录、一键安装 `CMake + clangd + Cortex-Debug` 调试全家桶。

3. **工具链与离线包**
   - 自定义安装根目录（默认 `E:\Tools\`，不硬编码 C 盘），支持代理开关与实时进度下载解压 `xPack OpenOCD 0.12`、`clangd`、`Ninja`、`CMake`、`Arm GNU Toolchain`。
   - 支持一键前置写入当前用户 `User PATH`（自动备份原值、绝不删除已有路径、绝不修改 `Machine PATH`）。
   - **免 Keil 独立 `.svd` 芯片库**：从开源 `cmsis-svd-data` 拉取各型号 `.svd` 保存到 `<根目录>\svd\`。
   - **Keil Pack 镜像离线安装（27 项官方 Pack + 多 Keil 实例探测）**：覆盖 STM32 全系列 22 个家族（F0/F1/F2/F3/F4/F7/G0/G4/H5/H7/H7RS/C0/N6/L0/L1/L4/L5/U0/U5/WB/WBA/WL）及 ARM CMSIS 6 / DSP / FreeRTOS / Compiler / Driver；支持无代理国内镜像自动回退；自动只读探测本机所有 Keil（区分 `MDK-ARM` / `C51` / `C251` / `C166` 与真实 `RTEPATH`），下载后可勾选“仅下载 `.pack`”或“自动安装配置到选中的 Keil MDK-ARM”，也支持将本地已有 `.pack` 一键导入目标 Keil。

4. **体感配置、快捷键与战队预设**
   - JSONC 容错合并写入 `settings.json`（兼容注释与尾随逗号，严格保留全部无关原有字段），支持 `clangd`、`CMake + Ninja`、`Cortex-Debug`、`material-icon-theme`、编码防乱码、丝滑滚动/光标、彩色括号、`stickyScroll`。
   - 一键绑定 Keil 肌肉记忆快捷键到 `keybindings.json`：`F7` 编译、`F8` 编译并烧录（不覆盖已有冲突绑定）。
   - 支持导出 / 导入 `.json` 战队标准预设。

5. **工程配置与 Keil 迁移**
   - **CubeMX CMake 一键配置**：扫描 `User/` 等自建目录写入 `CMakeLists.txt`；生成 `.clangd`（含 `Drivers/.*` 假报错屏蔽）；生成 `.vscode/tasks.json` 与 `launch.json`（开启 `liveWatch` + 自动匹配 `.svd` 与下载器）。
   - **STM32H7 专属体检与修补**：检查并一键补入 `STM32H7xx_FLASH.ld` 的 `.ram_d2 >RAM_D2` 段；调用 `arm-none-eabi-nm` 审计 `.elf` 符号表，筛查误落 `DTCMRAM (0x2000xxxx)` 的疑似 DMA 缓冲并给出 D-Cache 维护提示。
   - **旧 Keil `.uvprojx` 解析与迁移**：
     - 模式 A（零侵入）：在老工程根目录直接生成自包含 `.clangd`，实现 VS Code 0 红线毫秒跳转。
     - 模式 B（迁入 CMake）：提取业务源码、头文件路径与宏合并写入 CubeMX 生成的新 `CMakeLists.txt`（不硬转 Keil `.sct` 与启动汇编）。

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
│   └── project_migrator.py  # CMake注入 + .clangd + tasks/launch + H7体检 + .uvprojx迁移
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
