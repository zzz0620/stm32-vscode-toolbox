"""STM32 CubeMX CMake 一键配置、STM32H7 专属体检修补与 Keil .uvprojx 迁移引擎。"""

from __future__ import annotations

import os
import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager, write_json_atomic
from core.env_scanner import CREATE_NO_WINDOW

# 常见 STM32 系列到 OpenOCD target 脚本映射
SERIES_TO_OPENOCD_TARGET: list[tuple[str, str]] = [
    ("STM32H7", "target/stm32h7x.cfg"),
    ("STM32F4", "target/stm32f4x.cfg"),
    ("STM32F1", "target/stm32f1x.cfg"),
    ("STM32G4", "target/stm32g4x.cfg"),
    ("STM32F7", "target/stm32f7x.cfg"),
    ("STM32L4", "target/stm32l4x.cfg"),
    ("STM32F0", "target/stm32f0x.cfg"),
    ("STM32F3", "target/stm32f3x.cfg"),
    ("STM32G0", "target/stm32g0x.cfg"),
    ("STM32U5", "target/stm32u5x.cfg"),
    ("STM32WB", "target/stm32wbx.cfg"),
    ("STM32WL", "target/stm32wlx.cfg"),
]

# 常见 STM32 系列到 Cortex-M GCC mcpu 映射
SERIES_TO_MCPU: list[tuple[str, str]] = [
    ("STM32H7", "cortex-m7"),
    ("STM32F7", "cortex-m7"),
    ("STM32F4", "cortex-m4"),
    ("STM32G4", "cortex-m4"),
    ("STM32L4", "cortex-m4"),
    ("STM32F3", "cortex-m4"),
    ("STM32F1", "cortex-m3"),
    ("STM32F2", "cortex-m3"),
    ("STM32F0", "cortex-m0"),
    ("STM32G0", "cortex-m0plus"),
    ("STM32U5", "cortex-m33"),
]

RAM_D2_SECTION_SNIPPET = """
  /* D2 域 SRAM (0x30000000)，供 DMA1/DMA2 外设缓冲使用（DMA1 无法访问 DTCMRAM） */
  .ram_d2 (NOLOAD) : ALIGN(32)
  {
    *(.ram_d2)
    *(.ram_d2*)
  } >RAM_D2
"""

DMA_NAME_PATTERN = re.compile(
    r"(dma|buf|buffer|frame|fb_|_fb|lcd|spi|uart|usart|adc|dac|i2c|can|eth|rx|tx|ring|fifo|pool)",
    re.IGNORECASE,
)


@dataclass
class H7LinkerCheckResult:
    ld_path: str
    is_h7: bool
    has_ram_d2_memory: bool
    has_ram_d2_section: bool
    message: str


@dataclass
class ElfSymbolRisk:
    name: str
    address: int
    size: int
    region: str  # "DTCMRAM" | "AXI_SRAM" | "RAM_D2" | "RAM_D3" | "OTHER"
    risk_level: str  # "HIGH" | "INFO"
    reason: str


@dataclass
class ElfDmaAuditResult:
    elf_path: str
    total_symbols: int
    dtcm_risks: list[ElfSymbolRisk] = field(default_factory=list)
    ram_d2_buffers: list[ElfSymbolRisk] = field(default_factory=list)
    summary: str = ""
    advice: str = ""


@dataclass
class ProjectHealthItem:
    name: str
    status: str  # "ok" | "warning" | "missing"
    detail: str
    impact: str


@dataclass
class UvprojxInfo:
    uvprojx_path: str
    project_root: str
    target_name: str
    device: str
    mcpu: str
    openocd_target: str
    defines: list[str]
    include_paths: list[str]
    all_sources: list[str]
    user_sources: list[str]
    skipped_files: list[str]
    warnings: list[str] = field(default_factory=list)


def guess_openocd_target(hint: str) -> str:
    upper = hint.upper()
    for prefix, cfg in SERIES_TO_OPENOCD_TARGET:
        if prefix in upper:
            return cfg
    return "target/stm32f4x.cfg"


def guess_mcpu(device: str) -> str:
    upper = device.upper()
    for prefix, mcpu in SERIES_TO_MCPU:
        if prefix in upper:
            return mcpu
    return "cortex-m4"


def inspect_project_health(project_dir: Path | str) -> list[ProjectHealthItem]:
    """只读执行 CubeMX CMake 工程 6 项健康状态体检，并说明缺失影响。"""
    root = Path(project_dir)
    items: list[ProjectHealthItem] = []

    # 1. CMakeLists.txt
    cmake_file = root / "CMakeLists.txt"
    if cmake_file.is_file():
        items.append(ProjectHealthItem("CMakeLists.txt", "ok", "已存在", "CMake 构建入口正常"))
    else:
        items.append(ProjectHealthItem("CMakeLists.txt", "missing", "缺失", "无法使用 CMake 编译，需先在 CubeMX 选 Toolchain=CMake 生成"))

    # 2. CMakePresets.json
    presets_file = root / "CMakePresets.json"
    if presets_file.is_file():
        items.append(ProjectHealthItem("CMakePresets.json", "ok", "已存在", "F7/CMake Tools 可直接识别 Debug Preset"))
    else:
        items.append(ProjectHealthItem("CMakePresets.json", "warning", "未发现", "CubeMX 6.11+ 生成 CMake 工程时会附带此文件"))

    # 3. compile_commands.json
    cc_candidates = [
        root / "build" / "Debug" / "compile_commands.json",
        root / "build" / "compile_commands.json",
    ]
    cc_found = next((p for p in cc_candidates if p.is_file()), None)
    if cc_found is not None:
        items.append(
            ProjectHealthItem(
                "compile_commands.json",
                "ok",
                str(cc_found.relative_to(root).as_posix()),
                "clangd 可准确解析全部头文件路径与宏定义",
            )
        )
    else:
        items.append(
            ProjectHealthItem(
                "compile_commands.json",
                "warning",
                "尚未生成（需先执行一次 CMake 配置/编译）",
                "生成前 clangd 无法补全或跳转 HAL 库头文件；配好后按一次 F7 即可生成",
            )
        )

    # 4. .clangd
    clangd_file = root / ".clangd"
    if clangd_file.is_file():
        txt = clangd_file.read_text(encoding="utf-8", errors="ignore")
        if "Drivers/.*" in txt:
            items.append(ProjectHealthItem(".clangd", "ok", "已配置（含 Drivers/.* 静默）", "打开官方库头文件无假红线"))
        else:
            items.append(ProjectHealthItem(".clangd", "warning", "已存在但未屏蔽 Drivers/.*", "打开 HAL 头文件可能出现孤立头文件假红线，建议覆盖更新"))
    else:
        items.append(ProjectHealthItem(".clangd", "missing", "未生成", "勾选下方「生成 .clangd」可消除 GCC 专用参数与 HAL 假报错"))

    # 5. .vscode/tasks.json & launch.json
    tasks_ok = (root / ".vscode" / "tasks.json").is_file()
    launch_file = root / ".vscode" / "launch.json"
    launch_ok = launch_file.is_file()
    if tasks_ok and launch_ok:
        l_txt = launch_file.read_text(encoding="utf-8", errors="ignore")
        has_lw = "liveWatch" in l_txt
        items.append(
            ProjectHealthItem(
                ".vscode 调试/烧录配置",
                "ok" if has_lw else "warning",
                "tasks + launch 已就绪（含 liveWatch）" if has_lw else "已存在，但未开启 liveWatch",
                "F8 一键编译烧录与 F5 调试正常" if has_lw else "建议一键更新以开启调试不停机实时变量监控 (liveWatch)",
            )
        )
    else:
        items.append(
            ProjectHealthItem(
                ".vscode 调试/烧录配置",
                "missing",
                f"tasks={'有' if tasks_ok else '缺'}, launch={'有' if launch_ok else '缺'}",
                "缺失后无法按 F8 一键烧录或 F5 进入 Cortex-Debug 调试",
            )
        )

    # 6. STM32H7 .ram_d2 检查
    ld_files = list(root.glob("*.ld"))
    h7_ld = next((p for p in ld_files if "H7" in p.name.upper()), None)
    if h7_ld is not None:
        chk = inspect_h7_linker_script(h7_ld)
        if chk.has_ram_d2_section:
            items.append(ProjectHealthItem("STM32H7 .ram_d2", "ok", f"{h7_ld.name} 已包含", "DMA1/DMA2 外设缓冲可放入 RAM_D2 避免传输失败"))
        else:
            items.append(ProjectHealthItem("STM32H7 .ram_d2", "missing", f"{h7_ld.name} 缺失 .ram_d2", "H7 DMA1/2 无法访问 DTCMRAM，建议去「STM32H7 体检」子页一键补入"))
    else:
        items.append(ProjectHealthItem("STM32H7 .ram_d2", "ok", "非 H7 工程，无需此段", "F1/F4/G4 等系列无 DTCMRAM 隔离限制"))

    return items


def detect_project_name_and_chip(project_dir: Path | str) -> tuple[str, str]:
    """从 CMakeLists.txt / .ld / .ioc 推断工程名与芯片系列。"""
    root = Path(project_dir)
    proj_name = root.name
    chip_hint = ""

    cmake_file = root / "CMakeLists.txt"
    if cmake_file.is_file():
        text = cmake_file.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"set\s*\(\s*CMAKE_PROJECT_NAME\s+([^\s\)]+)\s*\)", text)
        if m:
            proj_name = m.group(1).strip().strip('"')

    for ld in root.glob("*.ld"):
        m = re.search(r"(STM32[A-Z0-9]+)", ld.name, re.IGNORECASE)
        if m:
            chip_hint = m.group(1).upper()
            break

    if not chip_hint:
        for ioc in root.glob("*.ioc"):
            text = ioc.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"Mcu\.UserName=(STM32[A-Z0-9]+)", text, re.IGNORECASE)
            if m:
                chip_hint = m.group(1).upper()
                break

    return proj_name, chip_hint or "STM32F407"


def find_svd_for_chip(chip_hint: str, search_roots: list[Path | str]) -> str:
    """按芯片型号优先在本地工具库与 Keil Packs 目录中匹配最合适的 .svd 文件。"""
    hint_up = re.sub(r"[^A-Z0-9]", "", chip_hint.upper())
    # 提取前缀，例如 STM32H743VI -> STM32H743, STM32H7
    prefixes = []
    if len(hint_up) >= 9:
        prefixes.append(hint_up[:9])
    if len(hint_up) >= 7:
        prefixes.append(hint_up[:7])
    if hint_up:
        prefixes.append(hint_up)

    candidates: list[tuple[int, Path]] = []
    for raw_root in search_roots:
        r = Path(raw_root)
        if not r.is_dir():
            continue
        for svd in r.rglob("*.svd"):
            stem_up = re.sub(r"[^A-Z0-9]", "", svd.stem.upper())
            for score, pref in enumerate(prefixes):
                if stem_up == pref:
                    candidates.append((score, svd))
                    break
                if stem_up.startswith(pref) or pref.startswith(stem_up):
                    candidates.append((score + 10, svd))
                    break

    if not candidates:
        return ""
    candidates.sort(key=lambda pair: (pair[0], len(pair[1].name)))
    return str(candidates[0][1].resolve()).replace("\\", "/")


def scan_user_sources(
    project_dir: Path | str,
    user_dirs: tuple[str, ...] = ("User", "App", "BSP", "Modules"),
) -> tuple[list[str], list[str]]:
    """扫描自建源码目录，返回相对 POSIX 路径的 (sources, include_dirs)。"""
    root = Path(project_dir).resolve()
    sources: list[str] = []
    include_dirs: set[str] = set()

    for dirname in user_dirs:
        sub = root / dirname
        if not sub.is_dir():
            continue
        has_header_in_sub = False
        for path in sorted(sub.rglob("*")):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            rel = path.relative_to(root).as_posix()
            if ext in (".c", ".cpp", ".cc", ".cxx"):
                sources.append(rel)
            elif ext in (".h", ".hpp", ".hh"):
                include_dirs.add(path.parent.relative_to(root).as_posix())
                has_header_in_sub = True
        if has_header_in_sub or any(s.startswith(f"{dirname}/") for s in sources):
            include_dirs.add(sub.relative_to(root).as_posix())

    return sorted(set(sources)), sorted(include_dirs)


def _inject_items_into_cmake_block(
    content: str,
    directive: str,
    items: list[str],
    fallback_anchor: str = "add_executable(",
) -> tuple[str, list[str]]:
    """向 CMakeLists.txt 指定的 target_xxx(${CMAKE_PROJECT_NAME} PRIVATE ...) 块中去重追加条目。"""
    if not items:
        return content, []

    pattern = re.compile(
        rf"({directive}\s*\(\s*\$\{{CMAKE_PROJECT_NAME\}}\s+PRIVATE\b)(.*?)(\))",
        re.DOTALL,
    )
    match = pattern.search(content)

    if match:
        header, body, closing = match.group(1), match.group(2), match.group(3)
        existing_tokens = {
            tok.strip().strip('"')
            for line in body.splitlines()
            for tok in [line.split("#", 1)[0].strip()]
            if tok
        }
        added = [item for item in items if item not in existing_tokens]
        if not added:
            return content, []

        addition_lines = "".join(f"    {item}\n" for item in added)
        new_body = body.rstrip() + "\n" + addition_lines
        new_block = f"{header}{new_body}{closing}"
        return content[: match.start()] + new_block + content[match.end() :], added

    # 若原文件未包含该指令块，则自动补充
    block = (
        f"\n{directive}(${{CMAKE_PROJECT_NAME}} PRIVATE\n"
        + "".join(f"    {item}\n" for item in items)
        + ")\n"
    )
    idx = content.find(fallback_anchor)
    if idx != -1:
        line_end = content.find("\n", idx)
        insert_pos = line_end + 1 if line_end != -1 else len(content)
        return content[:insert_pos] + block + content[insert_pos:], list(items)
    return content + block, list(items)


def inject_cmake_lists(
    cmake_path: Path | str,
    sources: list[str],
    include_dirs: list[str],
    defines: Optional[list[str]] = None,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, list[str]]:
    """去重合并源码、头文件目录与宏定义到根目录 CMakeLists.txt。"""
    p = Path(cmake_path)
    if not p.is_file():
        raise FileNotFoundError(f"未找到 CMakeLists.txt：{p}")

    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag="cmake_inject", description=f"注入 CMakeLists.txt 前备份 ({p.parent.name})")

    content = p.read_text(encoding="utf-8")
    content, added_src = _inject_items_into_cmake_block(content, "target_sources", sources)
    content, added_inc = _inject_items_into_cmake_block(content, "target_include_directories", include_dirs)
    content, added_def = _inject_items_into_cmake_block(content, "target_compile_definitions", defines or [])

    p.write_text(content, encoding="utf-8")
    return {
        "added_sources": added_src,
        "added_includes": added_inc,
        "added_defines": added_def,
    }


def generate_clangd_for_cmake(
    project_dir: Path | str,
    build_dir: str = "build/Debug",
    backup_mgr: Optional[BackupManager] = None,
) -> Path:
    """为 CubeMX CMake 工程生成 .clangd（含 Drivers/.* 孤立头文件假报错静默规则）。"""
    target = Path(project_dir) / ".clangd"
    if backup_mgr is not None and target.exists():
        backup_mgr.backup_file(target, tag="clangd_cmake", description="覆盖 .clangd 前备份")

    content = (
        "CompileFlags:\n"
        f"  CompilationDatabase: {build_dir}\n"
        "  Remove:\n"
        "    - -fcyclomatic-complexity\n"
        "    - -mthumb-interwork\n"
        "---\n"
        "If:\n"
        "  PathMatch: Drivers/.*\n"
        "Diagnostics:\n"
        '  Suppress: "*"\n'
    )
    target.write_text(content, encoding="utf-8")
    return target


def generate_vscode_tasks_and_launch(
    project_dir: Path | str,
    project_name: str,
    openocd_path: str,
    target_cfg: str,
    probe_type: str = "cmsis-dap",
    svd_path: str = "",
    elf_rel_path: Optional[str] = None,
    backup_mgr: Optional[BackupManager] = None,
) -> tuple[Path, Path]:
    """生成 .vscode/tasks.json 与 .vscode/launch.json（开启 liveWatch + SVD + 下载器优先排序）。"""
    root = Path(project_dir)
    vscode_dir = root / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)

    tasks_path = vscode_dir / "tasks.json"
    launch_path = vscode_dir / "launch.json"

    if backup_mgr is not None:
        if tasks_path.exists():
            backup_mgr.backup_file(tasks_path, tag="vscode_tasks", description="覆盖工程 tasks.json 前备份")
        if launch_path.exists():
            backup_mgr.backup_file(launch_path, tag="vscode_launch", description="覆盖工程 launch.json 前备份")

    ocd_posix = openocd_path.replace("\\", "/") if openocd_path else "openocd"
    elf_rel = elf_rel_path or f"build/Debug/{project_name}.elf"

    tasks_data = {
        "version": "2.0.0",
        "tasks": [
            {
                "label": "CMake: Build Debug",
                "type": "shell",
                "command": "cmake",
                "args": ["--build", "--preset", "Debug"],
                "group": {"kind": "build", "isDefault": True},
                "problemMatcher": ["$gcc"],
            },
            {
                "label": "Flash (OpenOCD DAP-Link)",
                "type": "shell",
                "dependsOn": "CMake: Build Debug",
                "command": ocd_posix,
                "args": [
                    "-f",
                    "interface/cmsis-dap.cfg",
                    "-f",
                    target_cfg,
                    "-c",
                    f"program {elf_rel} verify reset exit",
                ],
                "problemMatcher": [],
            },
            {
                "label": "Flash (OpenOCD ST-Link)",
                "type": "shell",
                "dependsOn": "CMake: Build Debug",
                "command": ocd_posix,
                "args": [
                    "-f",
                    "interface/stlink.cfg",
                    "-f",
                    target_cfg,
                    "-c",
                    f"program {elf_rel} verify reset exit",
                ],
                "problemMatcher": [],
            },
        ],
    }

    def _make_launch_entry(label: str, iface_cfg: str) -> dict:
        entry: dict = {
            "name": f"Debug {project_name} ({label} + OpenOCD)",
            "cwd": "${workspaceFolder}",
            "executable": f"${{workspaceFolder}}/{elf_rel}",
            "request": "launch",
            "type": "cortex-debug",
            "runToEntryPoint": "main",
            "servertype": "openocd",
            "configFiles": [iface_cfg, target_cfg],
            "liveWatch": {
                "enabled": True,
                "samplesPerSecond": 4,
            },
            "preLaunchTask": "CMake: Build Debug",
        }
        if svd_path:
            entry["svdFile"] = svd_path.replace("\\", "/")
        return entry

    dap_cfg = _make_launch_entry("DAP-Link", "interface/cmsis-dap.cfg")
    stlink_cfg = _make_launch_entry("ST-Link", "interface/stlink.cfg")

    configs = [stlink_cfg, dap_cfg] if probe_type.lower().startswith("stlink") else [dap_cfg, stlink_cfg]
    launch_data = {
        "version": "0.2.0",
        "configurations": configs,
    }

    write_json_atomic(tasks_path, tasks_data, indent=2)
    write_json_atomic(launch_path, launch_data, indent=2)
    return tasks_path, launch_path


def inspect_h7_linker_script(ld_path: Path | str) -> H7LinkerCheckResult:
    """检测 STM32H7 链接脚本是否包含 .ram_d2 >RAM_D2 段。"""
    p = Path(ld_path)
    if not p.is_file():
        return H7LinkerCheckResult(
            ld_path=str(p),
            is_h7=False,
            has_ram_d2_memory=False,
            has_ram_d2_section=False,
            message=f"未找到链接脚本：{p}",
        )

    text = p.read_text(encoding="utf-8", errors="ignore")
    is_h7 = bool(re.search(r"STM32H7|DTCMRAM", text, re.IGNORECASE))
    has_ram_d2_mem = bool(re.search(r"\bRAM_D2\b\s*\([^)]*\)\s*:", text))
    has_ram_d2_sec = bool(re.search(r"\.ram_d2\b[\s\S]{0,200}>\s*RAM_D2\b", text))

    if not is_h7:
        msg = "当前链接脚本非 STM32H7 系列（未见 DTCMRAM / STM32H7 定义）。"
    elif not has_ram_d2_mem:
        msg = "STM32H7 脚本中未定义 RAM_D2 内存区，请核对 CubeMX 芯片型号。"
    elif has_ram_d2_sec:
        msg = "已通过：包含 .ram_d2 >RAM_D2 段，DMA1/DMA2 外设缓冲可安全放置。"
    else:
        msg = "缺失 .ram_d2 >RAM_D2 段！DMA1/DMA2 无法访问 DTCMRAM (0x2000xxxx)，建议一键补入。"

    return H7LinkerCheckResult(
        ld_path=str(p),
        is_h7=is_h7,
        has_ram_d2_memory=has_ram_d2_mem,
        has_ram_d2_section=has_ram_d2_sec,
        message=msg,
    )


def patch_h7_linker_script(
    ld_path: Path | str,
    backup_mgr: Optional[BackupManager] = None,
) -> tuple[bool, str]:
    """一键向 STM32H7 链接脚本补入 `.ram_d2 >RAM_D2` 段（幂等安全）。"""
    check = inspect_h7_linker_script(ld_path)
    if not check.is_h7 or not check.has_ram_d2_memory:
        return False, check.message
    if check.has_ram_d2_section:
        return False, "无需修补：脚本已包含 .ram_d2 >RAM_D2 段。"

    p = Path(ld_path)
    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag="h7_ld_patch", description=f"补入 .ram_d2 前备份 {p.name}")

    text = p.read_text(encoding="utf-8", errors="ignore")
    discard_match = re.search(r"/\*\s*Remove information[\s\S]*?/DISCARD/|/DISCARD/", text)
    if discard_match:
        insert_pos = discard_match.start()
        new_text = text[:insert_pos] + RAM_D2_SECTION_SNIPPET + "\n" + text[insert_pos:]
    else:
        last_brace = text.rfind("}")
        if last_brace == -1:
            return False, "链接脚本结构异常：未找到 SECTIONS 闭合大括号。"
        new_text = text[:last_brace] + RAM_D2_SECTION_SNIPPET + "\n" + text[last_brace:]

    p.write_text(new_text, encoding="utf-8")
    return True, f"已成功向 {p.name} 补入 .ram_d2 (NOLOAD) : ALIGN(32) >RAM_D2 段。"


def _classify_h7_region(addr: int) -> str:
    if 0x20000000 <= addr < 0x20020000:
        return "DTCMRAM"
    if 0x24000000 <= addr < 0x24080000:
        return "AXI_SRAM"
    if 0x30000000 <= addr < 0x30048000:
        return "RAM_D2"
    if 0x38000000 <= addr < 0x38010000:
        return "RAM_D3"
    return "OTHER"


def analyze_elf_dma_risks(elf_path: Path | str, nm_path: str) -> ElfDmaAuditResult:
    """调用 arm-none-eabi-nm 解析 .elf 符号表，筛查误落 DTCMRAM (0x2000xxxx) 的疑似 DMA 缓冲。"""
    elf = Path(elf_path)
    if not elf.is_file():
        raise FileNotFoundError(f"未找到 ELF 文件：{elf}")
    if not nm_path or not Path(nm_path).is_file():
        raise FileNotFoundError(f"未找到 arm-none-eabi-nm：{nm_path}")

    proc = subprocess.run(
        [nm_path, "-S", "--size-sort", str(elf)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15.0,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"arm-none-eabi-nm 解析失败：{proc.stderr.strip()}")

    dtcm_risks: list[ElfSymbolRisk] = []
    ram_d2_buffers: list[ElfSymbolRisk] = []
    total = 0

    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        try:
            addr = int(parts[0], 16)
            size = int(parts[1], 16)
        except ValueError:
            continue
        sym_type = parts[2]
        sym_name = parts[3]
        total += 1

        # 仅关注 RAM 数据/BSS 全局或静态变量符号 (b/B/d/D/g/G/s/S/c/C)
        if sym_type.lower() not in ("b", "d", "g", "s", "c"):
            continue

        region = _classify_h7_region(addr)
        is_dma_like = bool(DMA_NAME_PATTERN.search(sym_name))

        if region == "RAM_D2":
            ram_d2_buffers.append(
                ElfSymbolRisk(
                    name=sym_name,
                    address=addr,
                    size=size,
                    region=region,
                    risk_level="INFO",
                    reason="已位于 RAM_D2（DMA1/DMA2 可访问，仍需注意 32B 对齐与 D-Cache 维护）",
                )
            )
        elif region == "DTCMRAM" and (is_dma_like or size >= 256):
            reason = (
                "名称命中 DMA/外设缓冲关键字且位于 DTCMRAM (0x2000xxxx)"
                if is_dma_like
                else f"位于 DTCMRAM 的较大数据缓冲（{size} B），若供 DMA 传输将导致 TEIF/数据错乱"
            )
            dtcm_risks.append(
                ElfSymbolRisk(
                    name=sym_name,
                    address=addr,
                    size=size,
                    region=region,
                    risk_level="HIGH" if is_dma_like else "INFO",
                    reason=reason,
                )
            )

    dtcm_risks.sort(key=lambda r: (0 if r.risk_level == "HIGH" else 1, -r.size))
    ram_d2_buffers.sort(key=lambda r: -r.size)

    high_cnt = sum(1 for r in dtcm_risks if r.risk_level == "HIGH")
    summary = (
        f"已解析 {total} 个符号：发现 {high_cnt} 个高风险疑似 DMA 缓冲误落 DTCMRAM，"
        f"{len(dtcm_risks) - high_cnt} 个大数组位于 DTCMRAM，{len(ram_d2_buffers)} 个缓冲已正确位于 RAM_D2。"
    )
    advice = (
        "修复建议：\n"
        "1. 供 DMA1/DMA2 使用的缓冲请添加 `__attribute__((section(\".ram_d2\"), aligned(32)))`；\n"
        "2. 若已开启 Cortex-M7 D-Cache：DMA 发送前调用 `SCB_CleanDCache_by_Addr()`，"
        "DMA 接收完成后调用 `SCB_InvalidateDCache_by_Addr()`（地址与长度均按 32 字节对齐），"
        "或在 MPU 中将 RAM_D2 配置为 Non-Cacheable。"
    )
    return ElfDmaAuditResult(
        elf_path=str(elf),
        total_symbols=total,
        dtcm_risks=dtcm_risks,
        ram_d2_buffers=ram_d2_buffers,
        summary=summary,
        advice=advice,
    )


def _norm_rel_from_uvprojx(uvprojx_dir: Path, project_root: Path, raw_rel: str) -> str:
    cleaned = raw_rel.strip().replace("\\", "/")
    if not cleaned:
        return ""
    resolved = (uvprojx_dir / cleaned).resolve()
    try:
        return resolved.relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return os.path.relpath(resolved, project_root.resolve()).replace("\\", "/")


def parse_uvprojx(uvprojx_path: Path | str) -> UvprojxInfo:
    """解析 Keil MDK .uvprojx XML，提取芯片、宏定义、头文件路径与源码清单。"""
    uv_file = Path(uvprojx_path).resolve()
    if not uv_file.is_file():
        raise FileNotFoundError(f"未找到 .uvprojx 文件：{uv_file}")

    uv_dir = uv_file.parent
    # CubeMX 默认把 .uvprojx 放在 MDK-ARM 子目录，此时工程根目录为其父目录
    project_root = uv_dir.parent if uv_dir.name.lower() in ("mdk-arm", "keil", "uv4", "uv5") else uv_dir

    tree = ET.parse(uv_file)
    root = tree.getroot()

    target = root.find(".//Targets/Target")
    if target is None:
        raise ValueError("无效的 .uvprojx 文件：未找到 <Target> 节点")

    target_name = (target.findtext("TargetName") or uv_file.stem).strip()
    device = (target.findtext(".//TargetOption/TargetCommonOption/Device") or "").strip()
    mcpu = guess_mcpu(device)
    openocd_target = guess_openocd_target(device)

    # 提取 C 编译器 Define 与 IncludePath
    define_raw = target.findtext(".//TargetArmAds/Cads/VariousControls/Define") or ""
    inc_raw = target.findtext(".//TargetArmAds/Cads/VariousControls/IncludePath") or ""

    defines = [d.strip() for d in re.split(r"[,;\s]+", define_raw) if d.strip()]
    include_paths: list[str] = []
    seen_inc: set[str] = set()
    for part in inc_raw.split(";"):
        rel = _norm_rel_from_uvprojx(uv_dir, project_root, part)
        if rel and rel not in seen_inc:
            seen_inc.add(rel)
            include_paths.append(rel)

    all_sources: list[str] = []
    user_sources: list[str] = []
    skipped_files: list[str] = []
    warnings: list[str] = []

    seen_src: set[str] = set()
    for fp_elem in target.findall(".//Groups/Group/Files/File/FilePath"):
        raw = (fp_elem.text or "").strip()
        if not raw:
            continue
        low = raw.lower()
        if low.endswith(".s") or low.endswith(".asm") or low.endswith(".sct") or low.endswith(".lib"):
            skipped_files.append(f"{raw}（Keil 专属启动/链接/库文件，不自动转换）")
            continue

        rel = _norm_rel_from_uvprojx(uv_dir, project_root, raw)
        if not rel or rel in seen_src:
            continue
        seen_src.add(rel)

        if rel.lower().endswith((".c", ".cpp", ".cc", ".cxx")):
            all_sources.append(rel)
            # 识别业务代码：非 Drivers/Middlewares/Core 官方生成文件
            top = rel.split("/", 1)[0].lower()
            if top not in ("drivers", "middlewares", "core", "mdk-arm"):
                user_sources.append(rel)

    if skipped_files:
        warnings.append(
            f"已跳过 {len(skipped_files)} 个 Keil 专属文件（如 .s 启动文件/.sct/.lib）："
            "迁移至 CMake 时请使用 CubeMX 生成的 GCC 启动文件与 .ld 链接脚本，严禁硬转 Keil 汇编与 .sct。"
        )
    if any("RVDS" in inc for inc in include_paths):
        warnings.append(
            "检测到 FreeRTOS RVDS 移植路径（portable/RVDS/...）：迁入 GCC CMake 时须由 CubeMX 自动切换为 GCC 移植层。"
        )

    return UvprojxInfo(
        uvprojx_path=str(uv_file),
        project_root=str(project_root),
        target_name=target_name,
        device=device or "STM32",
        mcpu=mcpu,
        openocd_target=openocd_target,
        defines=defines,
        include_paths=include_paths,
        all_sources=all_sources,
        user_sources=user_sources,
        skipped_files=skipped_files,
        warnings=warnings,
    )


def generate_clangd_for_keil_mode_a(
    info: UvprojxInfo,
    arm_gcc_exe: str = "",
    backup_mgr: Optional[BackupManager] = None,
) -> Path:
    """模式 A（零侵入）：在旧 Keil 工程根目录生成自包含 .clangd，0 红线毫秒跳转。"""
    root = Path(info.project_root)
    target = root / ".clangd"
    if backup_mgr is not None and target.exists():
        backup_mgr.backup_file(target, tag="clangd_keil_mode_a", description="覆盖 Keil 模式 A .clangd 前备份")

    flags: list[str] = [
        "--target=arm-none-eabi",
        f"-mcpu={info.mcpu}",
        "-mthumb",
        "-D__CC_ARM",
        "-D__STATIC_INLINE=static inline",
        "-D__ASM=__asm",
        "-D__IO=volatile",
    ]
    for d in info.defines:
        flags.append(f"-D{d}")
    for inc in info.include_paths:
        # 使用相对工程根目录的路径（clangd 以 .clangd 所在目录为基准）
        flags.append(f"-I{inc}")

    # 若检测到本机 arm-none-eabi-gcc，补充其标准库 include 目录（避免 <stdint.h> 报红）
    if arm_gcc_exe and Path(arm_gcc_exe).is_file():
        gcc_root = Path(arm_gcc_exe).parent.parent
        sys_inc = gcc_root / "arm-none-eabi" / "include"
        if sys_inc.is_dir():
            flags.append(f"-isystem{sys_inc.as_posix()}")

    lines = ["CompileFlags:", "  Add:"]
    for flag in flags:
        escaped = flag.replace('"', '\\"')
        lines.append(f'    - "{escaped}"')
    lines.extend(
        [
            "---",
            "If:",
            "  PathMatch: Drivers/.*",
            "Diagnostics:",
            '  Suppress: "*"',
            "",
        ]
    )

    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def migrate_keil_to_cmake_mode_b(
    info: UvprojxInfo,
    target_cmake_path: Path | str,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, list[str]]:
    """模式 B（迁入 CMake）：将旧 Keil 提取的业务 .c、业务头文件路径与额外宏合并写入新 CMakeLists.txt。"""
    # 过滤掉 Keil RVDS 移植目录与 CubeMX 已管理的 Drivers/Core/Middlewares
    filtered_includes: list[str] = []
    for inc in info.include_paths:
        low = inc.lower()
        top = low.split("/", 1)[0]
        if "rvds" in low or top in ("drivers", "middlewares", "core", "mdk-arm"):
            continue
        filtered_includes.append(inc)

    # 过滤掉 CubeMX 已默认定义的 STM32 系列宏与 USE_HAL_DRIVER，保留用户业务宏
    filtered_defines: list[str] = []
    for d in info.defines:
        up = d.upper()
        if up == "USE_HAL_DRIVER" or up.startswith("STM32"):
            continue
        filtered_defines.append(d)

    result = inject_cmake_lists(
        cmake_path=target_cmake_path,
        sources=info.user_sources,
        include_dirs=filtered_includes,
        defines=filtered_defines,
        backup_mgr=backup_mgr,
    )
    result["skipped_files"] = list(info.skipped_files)
    result["warnings"] = list(info.warnings)
    return result
