"""STM32 CubeMX CMake 一键配置、STM32H7 专属体检修补与 Keil .uvprojx 迁移引擎。"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager, read_jsonc_file, write_json_atomic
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
class MemoryRegionUsage:
    name: str
    origin: int
    length: int
    used: int
    pct: float


@dataclass
class TopSymbolItem:
    name: str
    kind: str  # "代码(Text)" | "常量(Rodata)" | "数据/BSS(RAM)"
    address: int
    size: int
    region: str


@dataclass
class ElfMemoryReport:
    elf_path: str
    arch: str
    text_bytes: int
    data_bytes: int
    bss_bytes: int
    regions: list[MemoryRegionUsage] = field(default_factory=list)
    top_symbols: list[TopSymbolItem] = field(default_factory=list)
    summary: str = ""


@dataclass
class FirmwareOpResult:
    ok: bool
    action: str
    summary: str
    command: str
    raw_output: str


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


def detect_freertos_and_rtt(project_dir: Path | str) -> tuple[bool, bool]:
    """只读检测工程中是否包含 FreeRTOS 或 SEGGER RTT 源码。"""
    root = Path(project_dir)
    if not root.is_dir():
        return False, False

    has_freertos = (
        (root / "Middlewares" / "Third_Party" / "FreeRTOS").is_dir()
        or any(root.glob("**/FreeRTOS.h"))
        or any(root.glob("**/freertos.c"))
    )
    has_rtt = any(root.glob("**/SEGGER_RTT.c")) or any(root.glob("**/SEGGER_RTT.h"))
    return has_freertos, has_rtt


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
    has_freertos, _ = detect_freertos_and_rtt(root)
    if tasks_ok and launch_ok:
        l_txt = launch_file.read_text(encoding="utf-8", errors="ignore")
        has_lw = "liveWatch" in l_txt
        has_rtos_cfg = '"rtos"' in l_txt
        if has_freertos and not has_rtos_cfg:
            items.append(
                ProjectHealthItem(
                    ".vscode 调试/烧录配置",
                    "warning",
                    "已存在，但检测到 FreeRTOS 未开启 rtos 线程视图",
                    "建议勾选「FreeRTOS 线程视图」重新生成 launch.json，调试时可看全部任务栈水位",
                )
            )
        else:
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


def _find_cmake_call_span(
    content: str,
    directive: str,
    require_private: bool = True,
) -> Optional[tuple[int, int, int]]:
    """通过括号深度配对定位 directive(${CMAKE_PROJECT_NAME} ...) 块（跳过注释与引号字符串）。

    返回 (match_start, body_start, close_paren_index)，未找到返回 None。
    """
    priv_part = r"\s+PRIVATE\b" if require_private else r""
    head_pat = re.compile(rf"{directive}\s*\(\s*\$\{{CMAKE_PROJECT_NAME\}}{priv_part}")
    m = head_pat.search(content)
    if not m:
        return None

    open_idx = content.find("(", m.start())
    if open_idx == -1:
        return None

    depth = 1
    i = open_idx + 1
    n = len(content)
    in_str = False
    while i < n:
        ch = content[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == "#":
            nl = content.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return m.start(), m.end(), i
        i += 1
    return None


def _inject_items_into_cmake_block(
    content: str,
    directive: str,
    items: list[str],
    fallback_anchor: str = "add_executable(",
) -> tuple[str, list[str]]:
    """向 CMakeLists.txt 指定的 target_xxx(${CMAKE_PROJECT_NAME} PRIVATE ...) 块中安全去重追加条目。"""
    if not items:
        return content, []

    span = _find_cmake_call_span(content, directive, require_private=True)
    if span is not None:
        m_start, body_start, close_idx = span
        header = content[m_start:body_start]
        body = content[body_start:close_idx]
        existing_tokens: set[str] = set()
        for line in body.splitlines():
            code_part = line.split("#", 1)[0].strip()
            if not code_part:
                continue
            for tok in re.findall(r'"[^"]+"|\S+', code_part):
                existing_tokens.add(tok.strip().strip('"'))

        added = [item for item in items if item not in existing_tokens]
        if not added:
            return content, []

        addition_lines = "".join(f"    {item}\n" for item in added)
        new_body = body.rstrip() + "\n" + addition_lines
        new_block = f"{header}{new_body})"
        return content[:m_start] + new_block + content[close_idx + 1 :], added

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
    if backup_mgr is not None:
        backup_mgr.backup_file(target, tag="clangd_cmake", description="更新 .clangd 前备份")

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


def merge_vscode_tasks_file(
    tasks_path: Path | str,
    new_tasks: list[dict],
    merge_existing: bool = False,
    backup_mgr: Optional[BackupManager] = None,
    backup_tag: str = "vscode_tasks",
) -> Path:
    """写入或按 label 幂等合并 .vscode/tasks.json（Monorepo 多板共存不互相覆盖）。"""
    p = Path(tasks_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag=backup_tag, description=f"更新 {p.name} 前备份")

    base_obj: dict = {}
    merged_tasks: list[dict] = []
    if merge_existing and p.is_file():
        existing = read_jsonc_file(p, default={})
        if isinstance(existing, dict):
            base_obj = dict(existing)
            if isinstance(existing.get("tasks"), list):
                new_labels = {str(t.get("label", "")) for t in new_tasks if isinstance(t, dict)}
                for item in existing["tasks"]:
                    if isinstance(item, dict) and str(item.get("label", "")) not in new_labels:
                        merged_tasks.append(item)
    merged_tasks.extend(new_tasks)

    # 若工作区存在多个 build 组任务（典型多板 Monorepo），不强抢 isDefault，让 Ctrl+Shift+B 弹出选择列表
    build_indices = [
        idx
        for idx, t in enumerate(merged_tasks)
        if isinstance(t, dict)
        and (t.get("group") == "build" or (isinstance(t.get("group"), dict) and t["group"].get("kind") == "build"))
    ]
    if len(build_indices) > 1:
        for idx in build_indices:
            merged_tasks[idx]["group"] = "build"

    base_obj.setdefault("version", "2.0.0")
    base_obj["tasks"] = merged_tasks
    write_json_atomic(p, base_obj, indent=2)
    return p


def merge_vscode_launch_file(
    launch_path: Path | str,
    new_configs: list[dict],
    merge_existing: bool = False,
    backup_mgr: Optional[BackupManager] = None,
    backup_tag: str = "vscode_launch",
) -> Path:
    """写入或按 name 幂等合并 .vscode/launch.json（保留 compounds / inputs 等顶层键）。"""
    p = Path(launch_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag=backup_tag, description=f"更新 {p.name} 前备份")

    base_obj: dict = {}
    merged_configs: list[dict] = []
    if merge_existing and p.is_file():
        existing = read_jsonc_file(p, default={})
        if isinstance(existing, dict):
            base_obj = dict(existing)
            if isinstance(existing.get("configurations"), list):
                new_names = {str(c.get("name", "")) for c in new_configs if isinstance(c, dict)}
                for item in existing["configurations"]:
                    if isinstance(item, dict) and str(item.get("name", "")) not in new_names:
                        merged_configs.append(item)
    merged_configs.extend(new_configs)

    base_obj.setdefault("version", "0.2.0")
    base_obj["configurations"] = merged_configs
    write_json_atomic(p, base_obj, indent=2)
    return p


def _rel_workspace_subdir(project_dir: Path, workspace_root: Optional[Path | str]) -> tuple[Path, str]:
    """返回 (目标工作区根目录, 子工程相对 POSIX 路径; 同目录时为 '.')。"""
    proj = project_dir.resolve()
    if not workspace_root:
        return proj, "."
    ws = Path(workspace_root).resolve()
    if ws == proj:
        return ws, "."
    try:
        rel = proj.relative_to(ws).as_posix()
        return ws, rel
    except ValueError:
        return ws, proj.as_posix()


def generate_stm32_workspace_settings(
    project_dir: Path | str,
    ninja_path: str = "",
    openocd_path: str = "",
    arm_gcc_bin_dir: str = "",
    build_dir: str = "build/Debug",
    workspace_root: Optional[Path | str] = None,
    portable_mode: bool = False,
    backup_mgr: Optional[BackupManager] = None,
) -> Path:
    """为 STM32 CubeMX CMake 工程生成/合并 .vscode/settings.json（支持 Monorepo 总仓合并与团队零硬编码模式）。"""
    proj = Path(project_dir).resolve()
    ws_dir, rel_sub = _rel_workspace_subdir(proj, workspace_root)
    is_monorepo = rel_sub != "."

    vscode_dir = ws_dir / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)
    settings_path = vscode_dir / "settings.json"

    if backup_mgr is not None:
        backup_mgr.backup_file(settings_path, tag="stm32_ws_settings", description="更新 STM32 工程 settings.json 前备份")

    existing = read_jsonc_file(settings_path, default={})
    if not isinstance(existing, dict):
        existing = {}

    patch: dict = {
        "cmake.configureOnOpen": True,
        "cmake.generator": "Ninja",
        "cmake.exportCompileCommandsFile": True,
        "cmake.statusbar.advanced": {
            "debug": {"visibility": "hidden"},
            "launch": {"visibility": "hidden"},
        },
        "editor.inlayHints.enabled": "offUnlessPressed",
    }

    if is_monorepo:
        # 自动维护 cmake.sourceDirectory（单子工程为字符串，多子工程自动升级为数组）
        src_entry = f"${{workspaceFolder}}/{rel_sub}" if not re.match(r"^[A-Za-z]:", rel_sub) else rel_sub
        prev_src = existing.get("cmake.sourceDirectory")
        if isinstance(prev_src, list):
            dirs = [str(x) for x in prev_src if str(x).strip()]
            if src_entry not in dirs:
                dirs.append(src_entry)
            patch["cmake.sourceDirectory"] = dirs
        elif isinstance(prev_src, str) and prev_src.strip() and prev_src.strip() != src_entry:
            patch["cmake.sourceDirectory"] = [prev_src.strip(), src_entry]
        else:
            patch["cmake.sourceDirectory"] = src_entry
    else:
        # 单工程模式不写死 --compile-commands-dir，由 .clangd 自治，保持与其他子工程兼容
        patch["clangd.arguments"] = [
            "--background-index",
            "--completion-style=detailed",
            "--header-insertion=never",
            "--query-driver=**/*arm-none-eabi-gcc*,**/*gcc*",
        ]

    # 非团队共享模式才把本机绝对路径写入工作区 settings.json；团队共享模式下统一走 User settings.json
    if not portable_mode:
        if ninja_path:
            cmake_cfg = dict(existing.get("cmake.configureSettings") or {})
            cmake_cfg["CMAKE_MAKE_PROGRAM"] = ninja_path.replace("\\", "/")
            patch["cmake.configureSettings"] = cmake_cfg
        if openocd_path:
            patch["cortex-debug.openocdPath"] = openocd_path.replace("\\", "/")
        if arm_gcc_bin_dir:
            patch["cortex-debug.armToolchainPath"] = arm_gcc_bin_dir.replace("\\", "/")

    merged = dict(existing)
    merged.update(patch)
    write_json_atomic(settings_path, merged, indent=2)
    return settings_path


def generate_vscode_tasks_and_launch(
    project_dir: Path | str,
    project_name: str,
    openocd_path: str,
    target_cfg: str,
    probe_type: str = "cmsis-dap",
    svd_path: str = "",
    elf_rel_path: Optional[str] = None,
    enable_rtos: bool = False,
    enable_rtt: bool = False,
    workspace_root: Optional[Path | str] = None,
    portable_mode: bool = False,
    task_prefix: str = "",
    merge_existing: bool = False,
    backup_mgr: Optional[BackupManager] = None,
) -> tuple[Path, Path]:
    """生成或合并 .vscode/tasks.json（无回显单行摘要 + Rebuild + Flash）与 launch.json（liveWatch + SVD + RTOS/RTT）。"""
    proj = Path(project_dir).resolve()
    ws_dir, rel_sub = _rel_workspace_subdir(proj, workspace_root)
    is_monorepo = rel_sub != "."
    should_merge = merge_existing or is_monorepo

    vscode_dir = ws_dir / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)
    tasks_path = vscode_dir / "tasks.json"
    launch_path = vscode_dir / "launch.json"

    if portable_mode:
        ocd_cmd = "${config:cortex-debug.openocdPath}"
        # 按具体 SVD 文件名拼接 ${config:embedded.svdDir}/<name>，支持 Monorepo 中 F4/H7 多板各自独立 SVD
        svd_val = f"${{config:embedded.svdDir}}/{Path(svd_path).name}" if svd_path else ""
    else:
        ocd_cmd = openocd_path.replace("\\", "/") if openocd_path else "openocd"
        svd_val = svd_path.replace("\\", "/") if svd_path else ""

    elf_rel = elf_rel_path or f"build/Debug/{project_name}.elf"
    if is_monorepo:
        cwd_var = f"${{workspaceFolder}}/{rel_sub}" if not re.match(r"^[A-Za-z]:", rel_sub) else rel_sub
        exec_var = f"{cwd_var}/{elf_rel}"
    else:
        cwd_var = "${workspaceFolder}"
        exec_var = f"${{workspaceFolder}}/{elf_rel}"

    prefix = task_prefix.strip()
    if not prefix and is_monorepo:
        prefix = f"{project_name}: "
    elif prefix and not prefix.endswith(" "):
        prefix = prefix + " "

    build_label = f"{prefix}Build Debug" if prefix else "CMake: Build Debug"
    rebuild_label = f"{prefix}Rebuild Debug" if prefix else "CMake: Rebuild Debug"
    flash_dap_label = f"{prefix}Flash (OpenOCD DAP-Link)" if prefix else "Flash (OpenOCD DAP-Link)"
    flash_st_label = f"{prefix}Flash (OpenOCD ST-Link)" if prefix else "Flash (OpenOCD ST-Link)"

    def _make_cmake_cmd(clean_first: bool, title: str) -> str:
        extra = " --clean-first" if clean_first else ""
        return (
            f"cmake --build --preset Debug{extra}; "
            f"if ($LASTEXITCODE -eq 0) {{ "
            f"$f = Get-Item '{elf_rel}'; "
            f"Write-Host \"[OK] {title}成功 - {project_name}.elf $([math]::Round($f.Length/1KB,1)) KB - 更新时间 $($f.LastWriteTime)\" -ForegroundColor Green "
            f"}} else {{ "
            f"Write-Host \"[FAIL] {title}失败 (退出码 $LASTEXITCODE)\" -ForegroundColor Red; exit $LASTEXITCODE }}"
        )

    cwd_opt = {"options": {"cwd": cwd_var}} if is_monorepo else {}
    new_tasks = [
        {
            "label": build_label,
            "type": "shell",
            "command": _make_cmake_cmd(False, f"{project_name} Debug 编译"),
            **cwd_opt,
            "group": "build" if is_monorepo else {"kind": "build", "isDefault": True},
            "presentation": {"echo": False, "clear": True},
            "problemMatcher": ["$gcc"],
        },
        {
            "label": rebuild_label,
            "type": "shell",
            "command": _make_cmake_cmd(True, f"{project_name} Debug 全量重编"),
            **cwd_opt,
            "presentation": {"echo": False, "clear": True},
            "problemMatcher": ["$gcc"],
        },
        {
            "label": flash_dap_label,
            "type": "shell",
            "dependsOn": build_label,
            "command": ocd_cmd,
            "args": [
                "-f",
                "interface/cmsis-dap.cfg",
                "-f",
                target_cfg,
                "-c",
                f'program "{elf_rel}" verify reset exit',
            ],
            **cwd_opt,
            "presentation": {"echo": False, "clear": False},
            "problemMatcher": [],
        },
        {
            "label": flash_st_label,
            "type": "shell",
            "dependsOn": build_label,
            "command": ocd_cmd,
            "args": [
                "-f",
                "interface/stlink.cfg",
                "-f",
                target_cfg,
                "-c",
                f'program "{elf_rel}" verify reset exit',
            ],
            **cwd_opt,
            "presentation": {"echo": False, "clear": False},
            "problemMatcher": [],
        },
    ]

    def _make_launch_entry(label: str, iface_cfg: str) -> dict:
        entry: dict = {
            "name": f"Debug {project_name} ({label} + OpenOCD)",
            "cwd": cwd_var,
            "executable": exec_var,
            "request": "launch",
            "type": "cortex-debug",
            "runToEntryPoint": "main",
            "servertype": "openocd",
            "configFiles": [iface_cfg, target_cfg],
            "liveWatch": {
                "enabled": True,
                "samplesPerSecond": 4,
            },
            "preLaunchTask": build_label,
        }
        if svd_val:
            entry["svdFile"] = svd_val
        if enable_rtos:
            entry["rtos"] = "FreeRTOS"
        if enable_rtt:
            entry["rttConfig"] = {
                "enabled": True,
                "address": "auto",
                "decoders": [{"label": "RTT Ch0", "port": 0, "type": "console"}],
            }
        return entry

    dap_cfg = _make_launch_entry("DAP-Link", "interface/cmsis-dap.cfg")
    stlink_cfg = _make_launch_entry("ST-Link", "interface/stlink.cfg")
    configs = [stlink_cfg, dap_cfg] if probe_type.lower().startswith("stlink") else [dap_cfg, stlink_cfg]

    merge_vscode_tasks_file(tasks_path, new_tasks, merge_existing=should_merge, backup_mgr=backup_mgr)
    merge_vscode_launch_file(launch_path, configs, merge_existing=should_merge, backup_mgr=backup_mgr)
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


def _parse_size_token(token: str) -> int:
    t = token.strip().upper()
    mult = 1
    if t.endswith("K"):
        mult = 1024
        t = t[:-1]
    elif t.endswith("M"):
        mult = 1024 * 1024
        t = t[:-1]
    return int(t, 0) * mult


def parse_ld_memory_regions(ld_path: Path | str) -> list[tuple[str, int, int]]:
    """解析链接脚本 MEMORY { ... } 块，返回 [(区段名, origin, length_bytes)]。"""
    p = Path(ld_path)
    if not p.is_file():
        return []
    text = p.read_text(encoding="utf-8", errors="ignore")
    m_block = re.search(r"\bMEMORY\s*\{([\s\S]*?)\}", text)
    if not m_block:
        return []

    regions: list[tuple[str, int, int]] = []
    line_re = re.compile(
        r"^\s*([A-Za-z0-9_]+)\s*(?:\([^)]*\))?\s*:\s*ORIGIN\s*=\s*([^,\s]+)\s*,\s*LENGTH\s*=\s*([^\s;/]+)",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in line_re.finditer(m_block.group(1)):
        name = match.group(1).strip()
        try:
            origin = _parse_size_token(match.group(2))
            length = _parse_size_token(match.group(3))
            if length > 0:
                regions.append((name, origin, length))
        except ValueError:
            continue
    return regions


def analyze_elf_memory_usage(
    elf_path: Path | str,
    nm_path: str,
    size_path: str = "",
    ld_path: str = "",
    top_n: int = 25,
) -> ElfMemoryReport:
    """兼容 ARM & RISC-V 的 ELF Flash/RAM 占用率与 Top 25 最大符号排行分析。"""
    elf = Path(elf_path)
    if not elf.is_file():
        raise FileNotFoundError(f"未找到 ELF 文件：{elf}")
    if not nm_path or not Path(nm_path).is_file():
        raise FileNotFoundError(f"未找到 nm 工具：{nm_path}")

    nm_exe = Path(nm_path)
    arch = "RISC-V" if "riscv" in nm_exe.name.lower() else "ARM"

    if not size_path:
        guessed_size = nm_exe.with_name(nm_exe.name.replace("-nm", "-size"))
        if guessed_size.is_file():
            size_path = str(guessed_size)

    # 1. 调用 size 读取精确 .text / .data / .bss
    text_b = data_b = bss_b = 0
    if size_path and Path(size_path).is_file():
        p_sz = subprocess.run(
            [size_path, str(elf)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=CREATE_NO_WINDOW,
        )
        if p_sz.returncode == 0:
            lines = [ln.strip() for ln in p_sz.stdout.splitlines() if ln.strip()]
            if len(lines) >= 2:
                cols = lines[1].split()
                if len(cols) >= 3 and cols[0].isdigit():
                    text_b, data_b, bss_b = int(cols[0]), int(cols[1]), int(cols[2])

    # 2. 尝试自动定位同工程 .ld 解析各存储区总容量
    raw_regions: list[tuple[str, int, int]] = []
    if ld_path and Path(ld_path).is_file():
        raw_regions = parse_ld_memory_regions(ld_path)
    else:
        for parent in (elf.parent, elf.parent.parent, elf.parent.parent.parent):
            lds = list(parent.glob("*.ld"))
            if lds:
                raw_regions = parse_ld_memory_regions(lds[0])
                if raw_regions:
                    break

    # 3. 调用 nm -S --size-sort -r 统计各区段符号体积与 Top N
    p_nm = subprocess.run(
        [str(nm_exe), "-S", "--size-sort", "-r", str(elf)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15.0,
        creationflags=CREATE_NO_WINDOW,
    )
    if p_nm.returncode != 0:
        raise RuntimeError(f"nm 解析失败：{p_nm.stderr.strip()}")

    region_used: dict[str, int] = {r[0]: 0 for r in raw_regions}
    top_symbols: list[TopSymbolItem] = []

    def _find_region(addr: int) -> str:
        for rname, rorg, rlen in raw_regions:
            if rorg <= addr < rorg + rlen:
                return rname
        if arch == "ARM":
            if 0x08000000 <= addr < 0x09000000:
                return "FLASH"
            return _classify_h7_region(addr)
        return "MEM"

    kind_map = {
        "t": "代码(Text)",
        "w": "代码(Weak)",
        "r": "常量(Rodata)",
        "d": "数据(Data)",
        "b": "未初始化(BSS)",
        "g": "小数据(RAM)",
        "s": "小BSS(RAM)",
        "c": "全局(Common)",
    }

    for line in p_nm.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        try:
            addr = int(parts[0], 16)
            sz = int(parts[1], 16)
        except ValueError:
            continue
        if sz <= 0:
            continue
        stype = parts[2].lower()
        sname = parts[3]
        reg = _find_region(addr)
        if reg in region_used:
            region_used[reg] += sz

        if len(top_symbols) < top_n:
            top_symbols.append(
                TopSymbolItem(
                    name=sname,
                    kind=kind_map.get(stype, stype.upper()),
                    address=addr,
                    size=sz,
                    region=reg,
                )
            )

    region_usages: list[MemoryRegionUsage] = []
    for rname, rorg, rlen in raw_regions:
        used = region_used.get(rname, 0)
        # 若 FLASH 区有精确 text+data，取较大值避免漏算启动向量/对齐填充
        if rname.upper() in ("FLASH", "XPI0") and (text_b + data_b) > used:
            used = text_b + data_b
        pct = min(100.0, round(used * 100.0 / rlen, 2)) if rlen > 0 else 0.0
        region_usages.append(MemoryRegionUsage(name=rname, origin=rorg, length=rlen, used=used, pct=pct))

    flash_kb = (text_b + data_b) / 1024.0
    ram_kb = (data_b + bss_b) / 1024.0
    summary = (
        f"[{arch}] Flash(text+data) = {flash_kb:.2f} KB ({text_b + data_b} B) | "
        f"RAM(data+bss) = {ram_kb:.2f} KB ({data_b + bss_b} B) | "
        f"已识别 {len(region_usages)} 个存储区，Top {len(top_symbols)} 大符号如下："
    )
    return ElfMemoryReport(
        elf_path=str(elf),
        arch=arch,
        text_bytes=text_b,
        data_bytes=data_b,
        bss_bytes=bss_b,
        regions=region_usages,
        top_symbols=top_symbols,
        summary=summary,
    )


def run_openocd_firmware_op(
    openocd_path: str,
    action: str,
    interface_cfg: str,
    target_cfg: str,
    firmware_path: str = "",
    bin_addr: str = "0x08000000",
    scripts_dir: str = "",
    board_cfg: str = "",
    timeout: float = 35.0,
) -> FirmwareOpResult:
    """执行独立固件烧录与芯片急救（flash / connect_under_reset / mass_erase / chip_info）。"""
    exe = Path(openocd_path)
    if not exe.is_file():
        return FirmwareOpResult(False, action, f"OpenOCD 路径无效：{openocd_path}", "", "")

    cmd: list[str] = [str(exe)]
    if scripts_dir and Path(scripts_dir).is_dir():
        cmd.extend(["-s", scripts_dir])
    cmd.extend(["-f", interface_cfg, "-f", target_cfg])
    if board_cfg:
        cmd.extend(["-f", board_cfg])

    is_stm32 = "stm32" in target_cfg.lower()

    if action == "flash":
        fw = Path(firmware_path)
        if not fw.is_file():
            return FirmwareOpResult(False, action, f"未找到固件文件：{firmware_path}", "", "")
        fw_posix = str(fw.resolve()).replace("\\", "/")
        if fw.suffix.lower() == ".bin":
            prog_cmd = f'program "{fw_posix}" {bin_addr.strip() or "0x08000000"} verify reset exit'
        else:
            prog_cmd = f'program "{fw_posix}" verify reset exit'
        cmd.extend(["-c", prog_cmd])
    elif action == "connect_under_reset":
        if is_stm32:
            cmd.extend(["-c", "reset_config srst_only srst_nogate connect_assert_srst; init; targets; shutdown"])
        else:
            cmd.extend(["-c", "init; reset halt; targets; shutdown"])
    elif action == "mass_erase":
        if is_stm32:
            cmd.extend(
                [
                    "-c",
                    "reset_config srst_only srst_nogate connect_assert_srst; init; reset halt; flash erase_sector 0 0 last; reset run; shutdown",
                ]
            )
        else:
            cmd.extend(["-c", "init; reset halt; flash erase_sector 0 0 last; shutdown"])
    elif action == "chip_info":
        cmd.extend(["-c", "init; targets; flash banks; flash info 0; shutdown"])
    else:
        return FirmwareOpResult(False, action, f"未知操作类型：{action}", "", "")

    cmd_str = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = "\n".join(x for x in (proc.stdout.strip(), proc.stderr.strip()) if x).strip()
        ok = proc.returncode == 0
    except subprocess.TimeoutExpired:
        return FirmwareOpResult(False, action, f"执行超时（>{timeout}s），请检查硬件连接与供电。", cmd_str, "")
    except OSError as exc:
        return FirmwareOpResult(False, action, f"启动 OpenOCD 失败：{exc}", cmd_str, "")

    action_titles = {
        "flash": "固件烧录并校验复位",
        "connect_under_reset": "复位状态连接探测 (Connect Under Reset)",
        "mass_erase": "全片擦除救砖 (Mass Erase)",
        "chip_info": "读取芯片 Flash 与内核信息",
    }
    title = action_titles.get(action, action)
    if ok:
        summary = f"{title}成功。"
    else:
        low = raw.lower()
        if "unable to find" in low or "open failed" in low:
            summary = f"{title}失败：未检测到下载器或驱动异常。"
        elif "error connecting dp" in low or "init mode failed" in low:
            summary = f"{title}失败：已连上下载器但无法连接目标芯片（请检查供电/SWD线或按住 RESET 键重试）。"
        else:
            summary = f"{title}失败（退出码 {proc.returncode}），请查看下方日志。"
    return FirmwareOpResult(ok=ok, action=action, summary=summary, command=cmd_str, raw_output=raw)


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
            # 识别业务代码：排除 Drivers/Middlewares/Core/Src/Inc/MDK-ARM 官方生成目录
            top = rel.split("/", 1)[0].lower()
            if top not in ("drivers", "middlewares", "core", "src", "inc", "mdk-arm"):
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
    if backup_mgr is not None:
        backup_mgr.backup_file(target, tag="clangd_keil_mode_a", description="更新 Keil 模式 A .clangd 前备份")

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
    target_root = Path(target_cmake_path).resolve().parent
    # 若存在 CubeMX 生成的子 CMakeLists.txt，读取其已包含的源码以避免任何重复编译
    cubemx_cmake = target_root / "cmake" / "stm32cubemx" / "CMakeLists.txt"
    cubemx_text = cubemx_cmake.read_text(encoding="utf-8", errors="ignore").lower() if cubemx_cmake.is_file() else ""

    src_root = Path(info.project_root).resolve()
    filtered_sources: list[str] = []
    for src in info.user_sources:
        # 跳过已被 stm32cubemx 编译的同名相对路径文件或两端均不存在的失效条目
        if (target_root / src).is_file() or (src_root / src).is_file():
            if cubemx_text and f"/{src.lower()}" in cubemx_text:
                continue
            filtered_sources.append(src)

    # 过滤掉 Keil RVDS 移植目录与 CubeMX 已管理的 Drivers/Core/Middlewares/Inc/Src
    filtered_includes: list[str] = []
    for inc in info.include_paths:
        low = inc.lower()
        top = low.split("/", 1)[0]
        if "rvds" in low or top in ("drivers", "middlewares", "core", "inc", "src", "mdk-arm"):
            continue
        if (target_root / inc).is_dir() or (src_root / inc).is_dir():
            filtered_includes.append(inc)

    # 过滤掉 CubeMX 默认宏与 Keil 专属编译器宏（如 __CC_ARM，若带入 GCC 会破坏 CMSIS 编译器分支）
    keil_only_prefixes = ("__CC_ARM", "__ARMCC_", "__UVISION", "__TARGET_FPU", "__FPU_USED")
    filtered_defines: list[str] = []
    seen_defs: set[str] = set()
    for d in info.defines:
        up = d.upper()
        if up == "USE_HAL_DRIVER" or up.startswith("STM32"):
            continue
        if any(up.startswith(pref) for pref in keil_only_prefixes):
            continue
        if d not in seen_defs:
            seen_defs.add(d)
            filtered_defines.append(d)

    result = inject_cmake_lists(
        cmake_path=target_cmake_path,
        sources=filtered_sources,
        include_dirs=filtered_includes,
        defines=filtered_defines,
        backup_mgr=backup_mgr,
    )
    result["skipped_files"] = list(info.skipped_files)
    result["warnings"] = list(info.warnings)
    return result


# ----------------------------------------------------------------------
# P0-3：Keil -> GCC 迁移兼容体检与本地 CMSIS-DSP 自动编库
# ----------------------------------------------------------------------
@dataclass
class KeilGccCompatIssue:
    category: str       # "stdint_conflict" | "keil_keyword" | "cmsis_dsp" | "rvds_residual"
    severity: str       # "error" | "warning" | "info"
    file_rel: str
    line_no: int
    detail: str
    suggestion: str


@dataclass
class KeilGccCompatReport:
    project_dir: str
    issues: list[KeilGccCompatIssue] = field(default_factory=list)
    needs_cmsis_dsp: bool = False
    has_packed_usage: bool = False
    has_manual_stdint: bool = False
    has_gcc_dsp_lib: bool = False
    summary: str = ""


_MANUAL_STDINT_RE = re.compile(
    r"^\s*typedef\s+(?:signed|unsigned)\s+(?:char|short|int|long)\b[^;]*\b(u?int(?:8|16|32|64)_t)\s*;"
)
_KEIL_KEYWORD_RE = re.compile(r"\b(__packed|__align\s*\(|__irq)\b")
_ARM_MATH_INC_RE = re.compile(r'#\s*include\s*[<"]arm_math\.h[>"]')


def scan_keil_gcc_compatibility(
    project_dir: Path | str,
    uvprojx_info: Optional[UvprojxInfo] = None,
) -> KeilGccCompatReport:
    """扫描旧 Keil 迁入 GCC 14 的四大高频兼容性坑并输出行号级诊断报告。"""
    root = Path(project_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"工程目录不存在：{root}")

    skip_dirs = {
        "drivers",
        "middlewares",
        "build",
        ".git",
        ".cache",
        "mdk-arm",
        "output",
        "cmake",
        ".vscode",
    }

    issues: list[KeilGccCompatIssue] = []
    needs_dsp = False
    has_packed = False
    has_manual_stdint = False

    # 检查 CMakeLists.txt 是否已链接 GCC CMSIS-DSP 静态库，或工程内是否已有 .a
    cmake_file = root / "CMakeLists.txt"
    cmake_text = cmake_file.read_text(encoding="utf-8", errors="ignore") if cmake_file.is_file() else ""
    has_gcc_dsp_lib = bool(re.search(r"libarm_cortexM[0-9a-zA-Z_]*math.*\.a", cmake_text, re.IGNORECASE))
    if "ARM_MATH_CM" in cmake_text:
        needs_dsp = True
    if uvprojx_info and any(d.upper().startswith("ARM_MATH_CM") for d in uvprojx_info.defines):
        needs_dsp = True

    # 检查 RVDS 残留
    rvds_dir = root / "Middlewares" / "Third_Party" / "FreeRTOS" / "Source" / "portable" / "RVDS"
    if rvds_dir.is_dir():
        issues.append(
            KeilGccCompatIssue(
                category="rvds_residual",
                severity="warning",
                file_rel=rvds_dir.relative_to(root).as_posix(),
                line_no=0,
                detail="检测到 Keil FreeRTOS RVDS 移植目录残留",
                suggestion="确保 CMake 只编译 portable/GCC 移植层（勿把 portable/RVDS 加入 Include 或源码）",
            )
        )

    packed_hits = 0
    for cur_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip_dirs]
        for fname in filenames:
            low = fname.lower()
            if not low.endswith((".c", ".h", ".cpp", ".hpp")):
                continue
            fpath = Path(cur_dir) / fname
            rel = fpath.relative_to(root).as_posix()
            try:
                lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            file_packed_reported = False
            for idx, line in enumerate(lines, start=1):
                stripped = line.strip()
                if stripped.startswith("//"):
                    continue
                m_std = _MANUAL_STDINT_RE.search(line)
                if m_std:
                    has_manual_stdint = True
                    issues.append(
                        KeilGccCompatIssue(
                            category="stdint_conflict",
                            severity="error",
                            file_rel=rel,
                            line_no=idx,
                            detail=f"手写 typedef {m_std.group(1)} 与 GCC newlib <stdint.h> 冲突",
                            suggestion="改用 #include <stdint.h> 替换手写基础整数 typedef（Keil 与 GCC 双向兼容）",
                        )
                    )
                if not file_packed_reported:
                    m_kw = _KEIL_KEYWORD_RE.search(line)
                    if m_kw:
                        has_packed = True
                        packed_hits += 1
                        file_packed_reported = True
                        if packed_hits <= 15:
                            issues.append(
                                KeilGccCompatIssue(
                                    category="keil_keyword",
                                    severity="warning",
                                    file_rel=rel,
                                    line_no=idx,
                                    detail=f"检测到 Keil 专属关键字 {m_kw.group(1)}",
                                    suggestion="改为 struct __attribute__((packed)) 或 CMSIS 通用 __PACKED_STRUCT（Keil/GCC 双向兼容）；切勿将 __packed 定义为空宏以免破坏通信协议字节对齐",
                                )
                            )
                if not needs_dsp and _ARM_MATH_INC_RE.search(line):
                    needs_dsp = True

    if needs_dsp and not has_gcc_dsp_lib:
        issues.append(
            KeilGccCompatIssue(
                category="cmsis_dsp",
                severity="error",
                file_rel="CMakeLists.txt",
                line_no=0,
                detail="工程引用了 arm_math.h / ARM_MATH_CM*，但未链接 GCC 版 CMSIS-DSP 静态库 (.a)",
                suggestion="点击「一键编译并链接本地 CMSIS-DSP 静态库 (.a)」，利用本机 Arm Packs 源码自动生成",
            )
        )

    err_cnt = sum(1 for x in issues if x.severity == "error")
    warn_cnt = sum(1 for x in issues if x.severity == "warning")
    if not issues:
        summary = "Keil → GCC 兼容体检通过：未发现 stdint 冲突、Keil 专属关键字或 CMSIS-DSP 缺库风险。"
    else:
        summary = f"共检出 {len(issues)} 项兼容风险（阻断级 {err_cnt} 项 / 警告 {warn_cnt} 项）。"

    return KeilGccCompatReport(
        project_dir=str(root),
        issues=issues,
        needs_cmsis_dsp=needs_dsp,
        has_packed_usage=has_packed,
        has_manual_stdint=has_manual_stdint,
        has_gcc_dsp_lib=has_gcc_dsp_lib,
        summary=summary,
    )


def _find_latest_pack_subdir(packs_root: Path, rel_glob: str) -> Optional[Path]:
    matches = [p for p in packs_root.glob(rel_glob) if p.is_dir()]
    if not matches:
        return None

    def _ver_key(p: Path) -> tuple[int, ...]:
        nums = re.findall(r"\d+", p.parent.name if p.name in ("Source", "Include") else p.name)
        return tuple(int(x) for x in nums) if nums else (0,)

    matches.sort(key=_ver_key, reverse=True)
    return matches[0]


def build_cmsis_dsp_gcc_static_lib(
    project_dir: Path | str,
    arm_gcc_bin_dir: str,
    mcpu: str = "cortex-m4",
    packs_dir: str = "",
    out_rel: str = "",
    link_to_cmake: bool = True,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, object]:
    """基于本机 Arm Packs 中的官方 ARM.CMSIS-DSP 源码，编译自包含 GCC 静态库 (.a) 并可选写入 CMakeLists.txt。"""
    proj = Path(project_dir).resolve()
    gcc_bin = Path(arm_gcc_bin_dir)
    gcc_exe = gcc_bin / "arm-none-eabi-gcc.exe"
    ar_exe = gcc_bin / "arm-none-eabi-ar.exe"
    if not gcc_exe.is_file() or not ar_exe.is_file():
        raise FileNotFoundError(f"未找到 arm-none-eabi-gcc / ar：{gcc_bin}")

    # 定位本地 ARM CMSIS-DSP 与 CMSIS Core 源码
    packs_candidates = []
    if packs_dir:
        packs_candidates.append(Path(packs_dir))
    packs_candidates.append(Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Arm" / "Packs")

    dsp_root: Optional[Path] = None
    core_inc: Optional[Path] = None
    for pk in packs_candidates:
        if not pk.is_dir():
            continue
        if dsp_root is None:
            dsp_root = _find_latest_pack_subdir(pk, "ARM/CMSIS-DSP/*")
        if core_inc is None:
            cand_core = _find_latest_pack_subdir(pk, "ARM/CMSIS/*/CMSIS/Core/Include")
            if cand_core:
                core_inc = cand_core

    if dsp_root is None or not (dsp_root / "Source").is_dir():
        raise FileNotFoundError(
            "未在本机 Arm Packs 中找到 ARM/CMSIS-DSP 源码目录；请先在第 3 页安装 ARM.CMSIS-DSP Pack。"
        )
    if core_inc is None:
        # 兜底使用工程自身的 Drivers/CMSIS/Include
        fallback_core = proj / "Drivers" / "CMSIS" / "Include"
        if fallback_core.is_dir():
            core_inc = fallback_core
        else:
            raise FileNotFoundError("未找到 CMSIS Core/Include 目录。")

    mcpu_low = mcpu.lower()
    arch_presets = {
        "cortex-m4": (["-mcpu=cortex-m4", "-mfpu=fpv4-sp-d16", "-mfloat-abi=hard", "-DARM_MATH_CM4", "-D__FPU_PRESENT=1U"], "libarm_cortexM4lf_math_gcc.a"),
        "cortex-m7": (["-mcpu=cortex-m7", "-mfpu=fpv5-d16", "-mfloat-abi=hard", "-DARM_MATH_CM7", "-D__FPU_PRESENT=1U"], "libarm_cortexM7lfdp_math_gcc.a"),
        "cortex-m33": (["-mcpu=cortex-m33", "-mfpu=fpv5-sp-d16", "-mfloat-abi=hard", "-DARM_MATH_CM33", "-D__FPU_PRESENT=1U"], "libarm_cortexM33lf_math_gcc.a"),
        "cortex-m3": (["-mcpu=cortex-m3", "-mfloat-abi=soft", "-DARM_MATH_CM3", "-D__FPU_PRESENT=0U"], "libarm_cortexM3l_math_gcc.a"),
        "cortex-m0": (["-mcpu=cortex-m0", "-mfloat-abi=soft", "-DARM_MATH_CM0", "-D__FPU_PRESENT=0U"], "libarm_cortexM0l_math_gcc.a"),
        "cortex-m0plus": (["-mcpu=cortex-m0plus", "-mfloat-abi=soft", "-DARM_MATH_CM0PLUS", "-D__FPU_PRESENT=0U"], "libarm_cortexM0plusl_math_gcc.a"),
    }
    arch_flags, default_lib_name = arch_presets.get(mcpu_low, arch_presets["cortex-m4"])

    # 核心必备浮点 DSP 源码 + 自动扫描工程 .c/.cpp/.h/.hpp 中额外引用的 arm_* 函数
    src_root = dsp_root / "Source"
    core_rel_sources = [
        "FastMathFunctions/arm_sin_f32.c",
        "FastMathFunctions/arm_cos_f32.c",
        "CommonTables/arm_common_tables.c",
        "MatrixFunctions/arm_mat_init_f32.c",
        "MatrixFunctions/arm_mat_add_f32.c",
        "MatrixFunctions/arm_mat_sub_f32.c",
        "MatrixFunctions/arm_mat_mult_f32.c",
        "MatrixFunctions/arm_mat_trans_f32.c",
        "MatrixFunctions/arm_mat_inverse_f32.c",
        "MatrixFunctions/arm_mat_scale_f32.c",
    ]
    used_syms: set[str] = set()
    for p in proj.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in (".c", ".cpp", ".cc", ".h", ".hpp"):
            continue
        low_parts = {part.lower() for part in p.parts}
        if low_parts & {"drivers", "middlewares", "build", ".git", "output"}:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        used_syms.update(re.findall(r"\b(arm_[a-z0-9_]+_(?:f32|f64|q31|q15|q7))\b", txt))

    c_files: list[Path] = []
    seen_c: set[str] = set()
    for rel in core_rel_sources:
        fp = src_root / rel
        if fp.is_file() and fp.name not in seen_c:
            seen_c.add(fp.name)
            c_files.append(fp)

    for sym in sorted(used_syms):
        fname = f"{sym}.c"
        if fname in seen_c:
            continue
        hit = next(src_root.rglob(fname), None)
        if hit and hit.is_file():
            seen_c.add(fname)
            c_files.append(hit)

    if not c_files:
        raise RuntimeError(f"在 {src_root} 下未找到可编译的 CMSIS-DSP 源文件。")

    target_rel = out_rel.strip().replace("\\", "/") if out_rel.strip() else f"lib/{default_lib_name}"
    out_lib = (proj / target_rel).resolve()
    out_lib.parent.mkdir(parents=True, exist_ok=True)

    dsp_inc = dsp_root / "Include"
    dsp_priv = dsp_root / "PrivateInclude"
    inc_flags = [f"-I{dsp_inc.as_posix()}", f"-I{core_inc.as_posix()}"]
    if dsp_priv.is_dir():
        inc_flags.append(f"-I{dsp_priv.as_posix()}")

    with tempfile.TemporaryDirectory(prefix="cmsis_dsp_build_") as tmp:
        tmp_dir = Path(tmp)
        objs: list[str] = []
        for cf in c_files:
            obj = tmp_dir / f"{cf.stem}.o"
            cmd = [
                str(gcc_exe),
                *arch_flags,
                "-mthumb",
                "-O2",
                "-ffunction-sections",
                "-fdata-sections",
                *inc_flags,
                "-c",
                str(cf),
                "-o",
                str(obj),
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"编译 {cf.name} 失败：{proc.stderr.strip() or proc.stdout.strip()}")
            objs.append(str(obj))

        if backup_mgr is not None:
            backup_mgr.backup_file(out_lib, tag="cmsis_dsp_lib", description="生成/更新 CMSIS-DSP 静态库前备份")
        if out_lib.exists():
            out_lib.unlink()
        ar_proc = subprocess.run(
            [str(ar_exe), "rcs", str(out_lib), *objs],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
        if ar_proc.returncode != 0:
            raise RuntimeError(f"打包静态库失败：{ar_proc.stderr.strip()}")

    cmake_linked = False
    cmake_file = proj / "CMakeLists.txt"
    if link_to_cmake and cmake_file.is_file():
        link_token = f"${{CMAKE_CURRENT_SOURCE_DIR}}/{target_rel}"
        txt = cmake_file.read_text(encoding="utf-8")
        if target_rel not in txt and out_lib.name not in txt:
            if backup_mgr is not None:
                backup_mgr.backup_file(cmake_file, tag="cmake_link_dsp", description="链接 CMSIS-DSP 静态库前备份")
            span = _find_cmake_call_span(txt, "target_link_libraries", require_private=False)
            if span is not None:
                _, _, close_idx = span
                new_txt = txt[:close_idx].rstrip() + f"\n    {link_token}\n)" + txt[close_idx + 1 :]
            else:
                new_txt = txt.rstrip() + f"\n\ntarget_link_libraries(${{CMAKE_PROJECT_NAME}}\n    {link_token}\n)\n"
            cmake_file.write_text(new_txt, encoding="utf-8")
            cmake_linked = True

    return {
        "lib_path": str(out_lib),
        "lib_rel": target_rel,
        "size_bytes": out_lib.stat().st_size,
        "compiled_sources": [c.name for c in c_files],
        "dsp_version": dsp_root.name,
        "cmake_linked": cmake_linked,
    }


# ----------------------------------------------------------------------
# P1-4：一键试编 + clangd --check 零红线验收
# ----------------------------------------------------------------------
@dataclass
class ProjectVerifyResult:
    ok: bool
    build_mode: str              # "cmake" | "ses" | "none"
    build_ok: bool
    build_rc: int
    build_summary: str
    build_output: str
    clangd_ok: bool
    clangd_checked_files: list[str] = field(default_factory=list)
    clangd_error_count: int = 0
    clangd_output: str = ""


def verify_project_build_and_clangd(
    project_dir: Path | str,
    clangd_path: str = "",
    sample_files: Optional[list[str]] = None,
    emproject_path: str = "",
    ses_embuild_path: str = "",
    cmake_preset: str = "Debug",
    extra_path_dirs: Optional[list[str]] = None,
    timeout: float = 120.0,
) -> ProjectVerifyResult:
    """后台一键试编工程并执行 clangd --check 零红线验收（兼容 CMake 与 SES 工程）。"""
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        return ProjectVerifyResult(
            ok=False,
            build_mode="none",
            build_ok=False,
            build_rc=-1,
            build_summary=f"工程目录不存在：{proj}",
            build_output="",
            clangd_ok=False,
        )

    build_mode = "none"
    build_cmd: list[str] = []
    if emproject_path and Path(emproject_path).is_file():
        build_mode = "ses"
        embuild = ses_embuild_path or "emBuild.exe"
        build_cmd = [embuild, "-config", cmake_preset or "Debug", Path(emproject_path).name]
        proj = Path(emproject_path).resolve().parent
    elif (proj / "CMakeLists.txt").is_file():
        build_mode = "cmake"
        if (proj / "CMakePresets.json").is_file():
            build_cmd = ["cmake", "--build", "--preset", cmake_preset or "Debug"]
        elif (proj / "build" / "Debug").is_dir():
            build_cmd = ["cmake", "--build", "build/Debug"]
        else:
            build_cmd = ["cmake", "--build", "build"]

    build_ok = False
    build_rc = -1
    build_out = ""
    build_summary = "未检测到可执行的构建工程（缺少 CMakeLists.txt 或 .emProject）。"

    if build_cmd:
        run_env = os.environ.copy()
        if extra_path_dirs:
            valid_extra = [str(Path(d)) for d in extra_path_dirs if d and Path(d).is_dir()]
            if valid_extra:
                run_env["PATH"] = ";".join(valid_extra) + ";" + run_env.get("PATH", "")
        try:
            proc = subprocess.run(
                build_cmd,
                cwd=str(proj),
                env=run_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
            build_rc = proc.returncode
            build_out = "\n".join(x for x in (proc.stdout.strip(), proc.stderr.strip()) if x).strip()
            build_ok = build_rc == 0
            if build_ok:
                build_summary = f"[{build_mode.upper()}] 编译通过（退出码 0）。"
            else:
                first_err = next((ln.strip() for ln in build_out.splitlines() if "error:" in ln.lower() or "failed" in ln.lower()), "")
                build_summary = f"[{build_mode.upper()}] 编译失败（退出码 {build_rc}）{('：' + first_err) if first_err else ''}"
        except subprocess.TimeoutExpired:
            build_summary = f"[{build_mode.upper()}] 编译超时（>{timeout}s）。"
        except OSError as exc:
            build_summary = f"[{build_mode.upper()}] 启动编译器失败：{exc}"

    # 挑选待检查的典型业务源码
    targets: list[Path] = []
    if sample_files:
        for sf in sample_files:
            cand = Path(sf) if Path(sf).is_absolute() else (proj / sf)
            if cand.is_file():
                targets.append(cand.resolve())
    else:
        preferred = [
            "Core/Src/main.c",
            "Src/main.c",
            "app/core0/main.c",
            "src/main.c",
        ]
        for rel in preferred:
            if (proj / rel).is_file():
                targets.append((proj / rel).resolve())
                break
        if not targets:
            for c_file in sorted(proj.rglob("*.c")):
                low_parts = {part.lower() for part in c_file.parts}
                if low_parts & {"drivers", "middlewares", "build", ".git", "sdk_support", "output"}:
                    continue
                targets.append(c_file.resolve())
                break

    clangd_exe = clangd_path if (clangd_path and Path(clangd_path).is_file()) else "clangd"
    clangd_ok = False
    clangd_err_total = 0
    clangd_logs: list[str] = []
    checked_rels: list[str] = []

    if targets:
        all_passed = True
        for tf in targets[:3]:
            try:
                rel_lbl = tf.relative_to(proj).as_posix()
            except ValueError:
                rel_lbl = tf.name
            checked_rels.append(rel_lbl)
            cmd = [
                clangd_exe,
                "--query-driver=**/*arm-none-eabi-gcc*,**/*gcc*",
                f"--check={tf.as_posix()}",
            ]
            try:
                cproc = subprocess.run(
                    cmd,
                    cwd=str(proj),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45.0,
                    creationflags=CREATE_NO_WINDOW,
                )
                raw = "\n".join(x for x in (cproc.stdout.strip(), cproc.stderr.strip()) if x).strip()
                m = re.search(r"All checks completed,\s*(\d+)\s*errors?", raw)
                if m:
                    err_n = int(m.group(1))
                    clangd_err_total += err_n
                    clangd_logs.append(f"[{rel_lbl}] All checks completed, {err_n} errors")
                    if err_n > 0:
                        all_passed = False
                        err_lines = [ln for ln in raw.splitlines() if ln.startswith("E[")][:5]
                        clangd_logs.extend(err_lines)
                else:
                    all_passed = False
                    clangd_logs.append(f"[{rel_lbl}] clangd 未返回标准完成行（退出码 {cproc.returncode}）")
            except (subprocess.TimeoutExpired, OSError) as exc:
                all_passed = False
                clangd_logs.append(f"[{rel_lbl}] clangd 执行失败：{exc}")
        clangd_ok = all_passed and clangd_err_total == 0
    else:
        clangd_logs.append("未找到可抽检的 .c 源文件。")

    return ProjectVerifyResult(
        ok=build_ok and clangd_ok,
        build_mode=build_mode,
        build_ok=build_ok,
        build_rc=build_rc,
        build_summary=build_summary,
        build_output=build_out,
        clangd_ok=clangd_ok,
        clangd_checked_files=checked_rels,
        clangd_error_count=clangd_err_total,
        clangd_output="\n".join(clangd_logs),
    )


# ----------------------------------------------------------------------
# P1-6：共享库目录（如 robofusionlib）上下文一键切换
# ----------------------------------------------------------------------
def configure_shared_lib_clangd(
    shared_lib_dir: Path | str,
    compile_db_dir: Path | str,
    arch: str = "arm",
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, str]:
    """为 Monorepo 中的平级共享库目录写入极简 .clangd，一键切换参考哪块板子的编译数据库。"""
    lib_dir = Path(shared_lib_dir).resolve()
    db_dir = Path(compile_db_dir).resolve()
    if not lib_dir.is_dir():
        raise FileNotFoundError(f"共享库目录不存在：{lib_dir}")
    if not db_dir.is_dir():
        raise FileNotFoundError(f"目标编译数据库目录不存在：{db_dir}")

    rel_db = os.path.relpath(db_dir, lib_dir).replace("\\", "/")
    clangd_path = lib_dir / ".clangd"
    if backup_mgr is not None:
        backup_mgr.backup_file(clangd_path, tag="shared_lib_clangd", description=f"切换共享库 {lib_dir.name} .clangd 前备份")

    if arch.lower().startswith("riscv"):
        removes = ["-mcpu=*", "-mext-dsp", "-march=rv32gcxv5"]
    else:
        removes = ["-fcyclomatic-complexity", "-mthumb-interwork"]

    lines = [
        "CompileFlags:",
        f"  CompilationDatabase: {rel_db}",
        "  Remove:",
        *[f"    - {flag}" for flag in removes],
        "",
    ]
    clangd_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "clangd_path": str(clangd_path),
        "compilation_database": rel_db,
        "arch": arch,
    }


def read_shared_lib_clangd_target(shared_lib_dir: Path | str) -> str:
    """只读读取共享库目录当前 .clangd 指向的 CompilationDatabase 路径。"""
    p = Path(shared_lib_dir) / ".clangd"
    if not p.is_file():
        return ""
    txt = p.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"CompilationDatabase:\s*(.+)", txt)
    return m.group(1).strip().strip('"').strip("'") if m else ""
