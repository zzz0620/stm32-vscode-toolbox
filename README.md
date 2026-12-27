# STM32 & HPM VS Code Toolbox (v1.8.0)

面向 STM32 与先楫 HPM6750 等 RISC-V 开发者 / 机器人战队的桌面配置与迁移工具（Python 3.11+ / PySide6）。用于部署「VS Code + CMake + GCC + Ninja + clangd + OpenOCD + 调试器」开发环境、多板 Monorepo 统一配置、旧 Keil 工程迁移，以及用 VS Code 替代 SEGGER Embedded Studio 开发 HPM 芯片。

> 逐页功能与底层原理见 [功能说明与技术原理.md](功能说明与技术原理.md)。

## 核心功能（8 栏导航，按要做的事分组）

窗口顶部有 **一键识别工程**：把工程文件夹、`.emProject`、`.uvprojx` 或 `.elf` 拖进去，自动判断是 HPM CMake / 老 SES / STM32 CubeMX / Keil 工程或固件，跳到对应页面并填好路径。

1. **环境体检**（只读）
   - 5 项就绪总览：编译链 / 代码补全 / OpenOCD 完整版 / IDE 环境 / 硬件下载器。
   - 检测 VS Code、STM32CubeMX、Keil 多实例（MDK-ARM / C51 / C251 / C166）、先楫 sdk_env、系统代理、User PATH 条目数与长度。
   - 扫描 PATH 与各固定磁盘常见目录中的 `arm-none-eabi-gcc/gdb`、`cmake`、`ninja`、`openocd`、`clangd`，标红缺 `stm32h7x.cfg` 的裁剪版 OpenOCD。
   - 识别已接入的 CMSIS-DAP / ST-Link / J-Link 与串口（OpenOCD 连接测试在「烧录与调试」页）。
   - 新人环境验收单：一键复制或导出 Markdown。

2. **工具链与离线包**
   - 下载解压 xPack OpenOCD、clangd、Ninja、CMake、Arm GNU Toolchain、先楫 sdk_env。所有压缩包做 SHA256 校验（GitHub 最新版取 Release API 的 digest，兜底直链使用内置哈希）；没有哈希时只走官方源，不经过第三方加速镜像。
   - 新版本解压并确认可执行文件存在后才替换旧版本，失败时保留原安装。
   - User PATH 前置写入：写入前快照（含注册表值类型），保留 `%USERPROFILE%` 等变量写法与 `REG_EXPAND_SZ` 类型，不删除已有条目，不修改 Machine PATH。读取 User PATH 失败时禁止写入。
   - 独立 `.svd`（cmsis-svd-data）与 27 个 Keil Pack 离线包；「安装到 Keil」默认不勾选。

3. **VS Code 插件**
   - 健康汇总（全家桶就绪率、冲突 / 冗余 / 孤儿目录数与体积）。
   - 孤儿目录判定同时对照默认配置与全部 VS Code Profiles 的 `extensions.json`，清单为空或损坏时拒绝判定；删除前再次核对。

4. **VS Code 设置**（工具路径、体感配置、快捷键与战队预设）
   - 11 项全局 `settings.json` 配置，附实际效果、当前状态与应用前变更预览；写入时原位修改，保留原文件注释与排版（结构特殊无法原位修改时会提前提示）。
   - 固定的编译输出：成功只显示一行「0 error，N warning，固件大小」，失败时逐行列出 error（可在问题面板点击跳转），完整日志在 `build/last_build.log`。
   - 工程文件夹可以随意移动或改名：路径全部是相对路径，编译时发现构建目录是在旧位置创建的会自动重新配置。
   - 统一快捷键：编译 / 编译并烧录 / 编译 + 烧录 + 调试，STM32 与 HPM 工程通用（默认 F7 / F8 / F5），按键可改，写入前检查与你自己的绑定、VS Code 默认快捷键、已装插件快捷键的冲突；战队预设导入导出（不含密钥）。
   - 这里填写的工具路径是全局唯一来源，其他页面统一读取。

5. **STM32 工程**（2 个子页）
   - **CubeMX CMake 配置**：按 CMake 语法解析 `CMakeLists.txt` 后追加业务源码 / 头文件目录（保留注释与换行风格，写前自检）；生成 `.clangd`；生成或合并 `.vscode/{settings,tasks,launch}.json`，默认保留用户已有任务与调试配置。支持多板 Monorepo（`cmake.sourceDirectory` 自动升级为数组）与团队零硬编码模式（`${config:...}` 占位符）。一键试编（首次自动执行 configure）+ `clangd --check` 验收；平级共享库 `.clangd` 上下文切换。
   - **旧 Keil 迁移**：解析 `.uvprojx`（多 Target、排除不参与编译的文件）；模式 A 零侵入 `.clangd`；模式 B 迁入 CMake（跨目录自动换算相对路径）；Keil → GCC 兼容体检（先去除注释再扫描）；CMSIS-DSP 编库：编译 Pack 自带的分组聚合源文件（FFT、矩阵、滤波等全部函数），ABI 取自工程真实编译参数，识别不出内核时报错而不是默认 M4。

6. **先楫 HPM 工程**（顶部 sdk_env + 3 个子页）
   - 顶部选一次 sdk_env，三个子页共用。
   - **新建 / 复刻工程**：板卡列表与编译类型直接读取所选 hpm_sdk（`boards/*/<板卡>.yaml`、`cmd_params.yaml`，与官方 start_gui 同一套规则），配置任务显式传 `HPM_BUILD_TYPE`（默认 `flash_xip` / `flash_sdram_xip`，不再落到只能在 RAM 中运行的 `ram`）；两种模式：新建 = 选板卡 → 在工具箱内置的引脚表里改引脚（下拉框只列出该芯片能接的引脚，重复占用标红）→ 选空白或例程、勾中间件 → 生成；复刻 = 选一个战队工程文件夹 → 生成（板卡、下载器、编译类型、战队库全部自动识别）。底层流程：① 板卡方案（战队自己的板卡目录，含默认引脚分配；可扫描战队工程一键导入，没有 yaml / cfg 的老 SES 板卡目录自动补齐，也可以评估板为底新建）→ ② 引脚文件（先楫官方 HPM Pinmux Tool 的 `.hpmpc`，可一键在 VS Code 插件中编辑，套用时只重新生成 CAN/UART/SPI/I2C/PWM/USB/GPTMR 的 `init_xxx_pins()`，GPIO 与手改内容保留）→ ③ 来源（空白 / SDK 例程 / 战队工程：CMake 工程直接复制，引用的 robofusionlib 等子模块按记录的 commit 自动找齐；老 SES 双核工程 `.emProject` 自动转换为 CMake 工程）→ ④ 中间件（FreeRTOS / CherryUSB CDC / hpm_math 软件实现）→ ⑤ 可选「附带战队库」（按参考工程实际编译的文件加入 robofusionlib 等，作为 git 子模块带 `.gitmodules`，可 `git submodule update --remote` 重新拉取）与「把 SDK 库复制进工程」（官方 localize_sdk.py，裁剪后约 10 MB）→ 生成。板卡复制进工程 `boards/`，CMakeLists 自带 `BOARD` 与 `BOARD_SEARCH_PATH`，提交 Git 后队友直接能编。生成后立即执行一次 CMake 配置，VS Code 打开就有代码提示。
   - **已有 CMake 工程**：生成 / 合并 VS Code 配置（团队模式、Monorepo，首次 `Ctrl+Shift+B` 自动执行 CMake 配置）。有自己的板卡 / 编译类型 / 下载器选择，工程自带 `boards/<板卡>` 时自动选中。
   - **老 SES 工程**：方案 1（展开 `$(ProjectDir)` 等宏与自定义 `macros`，生成 compile_commands.json + .clangd），可选生成 emBuild 编译任务与 OpenOCD 烧录 / 调试；烧录脚本直接取自 `.emProject` 的 GDB Server 命令行，与 SES 一致。


7. **烧录与调试**（3 个子页，STM32 与 HPM 通用）
   - **连接测试与烧录**：只读连接测试（`init; targets; shutdown`）、`.elf/.hex/.bin` 烧录（路径含空格也可）、Connect Under Reset、读取芯片信息、全片擦除（遍历全部 Flash bank）。HPM 的下载器 / SoC / 板卡脚本直接列出所选 SDK `boards/openocd` 下的文件，可选工程自带板卡的 `.cfg`；下载器速率可降到 1000 / 500 / 100 kHz。失败时按 OpenOCD 输出给出中文排查建议（JTAG 线没接通、IDCODE 不对、找不到 Flash bank、下载器被占用等）。
   - **串口 / RTT 曲线**：多通道实时曲线 + 串口终端。数据来源：USB 串口（含 DAPLink 虚拟串口）、TCP（[windowsair/wireless-esp8266-dap](https://github.com/windowsair/wireless-esp8266-dap) 的 UART TCP Bridge，默认端口 1234，连接后首包发送波特率）、RTT（经 OpenOCD，从 ELF 找 `_SEGGER_RTT`，不占串口、不复位芯片）。数据格式兼容 VOFA+：CSV / 空格分隔、`前缀:1,2,3`（FireWater）、`名字=数值` 键值对、JustFloat 二进制；可暂停、调整点数、按通道显示 / 隐藏、导出 CSV。
   - **Flash/RAM 与 H7 审计**：按 ELF 头（含大小端）识别 ARM / RISC-V，自动选用 `*_FLASH.ld`，存储区占用率 + Top 25 符号；仅在链接脚本含 DTCMRAM / RAM_D2 时执行 H7 DMA 风险审计；`.ram_d2` 段一键补入（只在 SECTIONS 块内修改）。

8. **备份回滚**
   - 每次写盘前快照（新建文件记录 `existed=False`）；还原前先给当前状态再拍一张快照，还原本身可撤销；确认框会说明「覆盖」还是「删除」。
   - 备份位于 `%LOCALAPPDATA%\STM32_VSCode_Toolbox\backups`（可用 `STM32_TOOLBOX_HOME` 覆盖），旧版本放在程序目录 `backups\` 下的快照仍可查看与还原。

所有耗时操作在后台线程执行：同类任务互斥、按钮自动禁用、可取消（结束 openocd / cmake 等子进程树），关窗时先请求取消、全部停止后再退出。

## 安全边界

- 不写 HKLM 注册表，不改 Machine PATH；唯一的注册表写入是 `HKCU\Environment\Path`（用户确认后，且已快照）。
- 所有写文件操作都先快照，再原子替换写入。
- 下载的可执行压缩包必须通过 SHA256 校验才会解压。
- 仓库内生成的 `.vscode/` 在团队模式下不含任何本机绝对路径。

## 目录结构

```text
├── main.py                    # 启动入口（单实例锁 + 异常日志）
├── core/                      # 业务逻辑，不依赖界面
│   ├── paths.py               # 程序数据目录、固定盘符与工具探测根目录（统一路径解析层）
│   ├── proc.py                # 可取消 / 可超时的子进程与 CancelToken
│   ├── winenv.py              # User PATH 读写（保留 REG_EXPAND_SZ）
│   ├── textio.py / jsonc.py   # 保留换行与注释的原子文本 / JSONC 读写
│   ├── backup.py              # 快照备份与回滚
│   ├── env_scanner.py         # 环境、PATH 冲突、硬件扫描、验收单
│   ├── extensions.py          # VS Code 插件分类、孤儿目录、装卸
│   ├── downloader.py          # 工具链 / SVD / Keil Pack 下载与 User PATH 前置
│   ├── vscode_config.py       # 全局 settings.json 体感配置、战队预设
│   ├── keybind.py             # 统一快捷键（编译 / 编译并烧录 / 调试）与冲突检查
│   ├── chip_db.py             # STM32 系列 → OpenOCD target / 内核 / ABI
│   ├── cmake_ops.py           # CMakeLists.txt 解析与注入
│   ├── vscode_workspace.py    # .vscode / .clangd 统一生成管线
│   ├── stm32_workspace.py     # STM32 工程配置、工程体检、共享库上下文
│   ├── keil_migrate.py        # Keil 解析、模式 A/B、兼容体检、CMSIS-DSP
│   ├── project_verify.py      # 一键试编 + clangd 验收
│   ├── project_detect.py      # 一键识别工程类型并路由到对应页面
│   ├── elf_audit.py           # ELF 占用、H7 链接脚本、DMA 审计
│   ├── flash_ops.py           # 连接测试、烧录与芯片急救、OpenOCD 报错诊断（STM32 / HPM）
│   ├── serial_plot.py         # 串口 / TCP / RTT 数据解析（CSV、键值对、VOFA+ 格式）与通道缓存
│   └── hpm/                   # 先楫 HPM
│       ├── common.py          # 共用常量（跳过目录、SDK 头文件判断）与 git 调用
│       ├── sdk.py             # sdk_env 探测
│       ├── board.py           # 读取 hpm_sdk 板卡 / 例程 / 编译类型 yaml
│       ├── board_lib.py       # 板卡方案库：导入 / 扫描 / 补齐 yaml 与 cfg / 套用引脚文件
│       ├── pinmux.py          # .hpmpc（新旧两种格式）→ pinmux.c / pinmux.h
│       ├── pintable.py        # 引脚表：SoC 可选引脚、冲突检查、生成工程板卡的 pinmux.c
│       ├── workspace.py       # hpm_sdk CMake 工程的 VS Code 配置与首次 CMake 配置
│       ├── ses.py             # 老 SES：安装探测、.emProject 解析、方案 1、emBuild 任务
│       ├── ses_convert.py     # 老 SES 工程（.emProject + sdk_support）→ CMake 工程
│       ├── project.py         # 新建工程：板卡复制、中间件开关、战队模板与子模块
│       ├── teamlib.py         # 战队库：按参考工程选文件、配置头文件、登记为 git 子模块
│       └── localize.py        # 把 SDK 库复制进工程（官方 localize_sdk.py + 裁剪未用中间件）
├── ui/
│   ├── main_window.py         # 主窗口骨架、一键识别工程、日志区、关窗流程
│   ├── task_runner.py         # 后台任务调度（互斥 / 取消 / 异常）
│   ├── app_state.py           # 跨页面共享状态（工具路径、选中的 sdk_env 等）
│   ├── common.py              # 样式、自动换行按钮行、页面基类
│   └── pages/
│       ├── env_page.py / downloader_page.py / extensions_page.py / vscode_config_page.py / backup_page.py
│       ├── stm32_page.py      # STM32 工程：cmake_tab.py + keil_tab.py
│       ├── hpm_page.py        # 先楫 HPM 工程：hpm/ 下的 sdk_env 选择条与三个子页
│       ├── hpm/               # common.py、new_project_tab.py、existing_tab.py、ses_tab.py、pin_widget.py
│       └── debug_page.py      # 烧录与调试：flash_tab.py + serial_tab.py + elf_tab.py
├── tests/
│   ├── test_core.py           # 核心逻辑（本机依赖缺失时显示为 skipped）
│   ├── test_features.py       # 曲线解析、OpenOCD 诊断、SES 脚本提取、一键识别、HPM 页面结构
│   └── test_ui.py             # 离屏界面冒烟与 TaskRunner 测试
├── build_exe.ps1              # 先跑测试再打包单文件 exe，并生成 .sha256
└── requirements.txt
```

## 快速启动与测试

```powershell
python -m pip install -r requirements.txt
```

```powershell
python main.py
```

```powershell
$env:QT_QPA_PLATFORM = "offscreen"; python -m unittest tests.test_core tests.test_ui tests.test_features -v
```

```powershell
.\build_exe.ps1
```

测试中依赖本机环境的用例可通过环境变量指定：`TOOLBOX_SAMPLE_KEIL`、`TOOLBOX_SAMPLE_H7`、`TOOLBOX_SAMPLE_SES`（样本工程，只读）、`TOOLBOX_ARM_GCC_BIN`、`TOOLBOX_PACKS_DIR`。缺失时对应用例显示为 skipped。

额外的工具 / sdk_env 探测目录可通过 `STM32_TOOLBOX_TOOL_DIRS`、`STM32_TOOLBOX_SDK_DIRS`（`;` 分隔）添加。

## 发布

`build_exe.ps1` 生成 `dist\STM32_VSCode_Toolbox_v<版本>.exe` 与同名 `.sha256`。Release 只上传这两个文件，不要打包整个 `dist\` 目录。

## 开源协议

[MIT License](LICENSE)
