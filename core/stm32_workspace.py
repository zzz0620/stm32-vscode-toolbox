"""STM32 CubeMX CMake 工程：.clangd、.vscode/{settings,tasks,launch}.json、工程体检与共享库上下文切换。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from core.backup import BackupManager
from core.cmake_ops import iter_project_files, read_build_presets
from core.elf_audit import inspect_h7_linker_script, pick_linker_script
from core.keybind import compound_flash_task
from core.vscode_workspace import (
    ARM_GCC_ONLY_FLAGS,
    CLANGD_BASE_ARGS,
    RISCV_GCC_ONLY_FLAGS,
    clangd_yaml,
    merge_settings,
    merge_vscode_launch_file,
    merge_vscode_tasks_file,
    openocd_program_cmd,
    ps_build_command,
    ps_stale_build_guard,
    ps_quote,
    resolve_layout,
    shell_task,
    to_posix,
    write_text_with_backup,
)


@dataclass
class ProjectHealthItem:
    name: str
    status: str  # "ok" | "warning" | "missing"
    detail: str
    impact: str


# ----------------------------------------------------------------------
# 只读检测
# ----------------------------------------------------------------------
def detect_freertos_and_rtt(project_dir: Path | str) -> tuple[bool, bool]:
    """只读检测工程中是否包含 FreeRTOS 或 SEGGER RTT 源码（跳过 build 等目录）。"""
    root = Path(project_dir)
    if not root.is_dir():
        return False, False
    has_freertos = (root / "Middlewares" / "Third_Party" / "FreeRTOS").is_dir()
    has_rtt = False
    for f in iter_project_files(root, (".h", ".c"), ()):
        low = f.name.lower()
        if low in ("freertos.h", "freertos.c"):
            has_freertos = True
        elif low in ("segger_rtt.c", "segger_rtt.h"):
            has_rtt = True
        if has_freertos and has_rtt:
            break
    return has_freertos, has_rtt


_SVD_SKIP_DIRS = {"documentation", "doc", "docs", "drivers", "examples", "projects", "middlewares", "utilities", "templates", "boards"}


def _iter_svd_files(root: Path, max_depth: int = 7) -> Iterable[Path]:
    base_depth = len(root.parts)
    for cur, dirnames, filenames in os.walk(root):
        depth = len(Path(cur).parts) - base_depth
        if depth >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = [d for d in dirnames if d.lower() not in _SVD_SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if f.lower().endswith(".svd"):
                yield Path(cur) / f


def find_svd_for_chip(chip_hint: str, search_roots: list[Path | str]) -> str:
    """按芯片型号在本地工具库与 Keil Packs 目录中匹配最合适的 .svd（限深遍历，跳过文档与例程目录）。"""
    hint_up = re.sub(r"[^A-Z0-9]", "", chip_hint.upper())
    if not hint_up:
        return ""
    prefixes = []
    if len(hint_up) >= 9:
        prefixes.append(hint_up[:9])
    if len(hint_up) >= 7:
        prefixes.append(hint_up[:7])
    prefixes.append(hint_up)

    candidates: list[tuple[int, Path]] = []
    for raw_root in search_roots:
        r = Path(raw_root)
        if not r.is_dir():
            continue
        for svd in _iter_svd_files(r):
            stem_up = re.sub(r"[^A-Z0-9]", "", svd.stem.upper())
            for score, pref in enumerate(prefixes):
                if stem_up == pref:
                    candidates.append((score, svd))
                    break
                if len(stem_up) >= 7 and (stem_up.startswith(pref) or pref.startswith(stem_up)):
                    candidates.append((score + 10, svd))
                    break

    if not candidates:
        return ""
    candidates.sort(key=lambda pair: (pair[0], len(pair[1].name)))
    return to_posix(str(candidates[0][1].resolve()))


def inspect_project_health(project_dir: Path | str, workspace_root: Optional[Path | str] = None) -> list[ProjectHealthItem]:
    """只读执行 CubeMX CMake 工程 6 项健康状态体检，并说明缺失影响。"""
    root = Path(project_dir)
    items: list[ProjectHealthItem] = []

    if (root / "CMakeLists.txt").is_file():
        items.append(ProjectHealthItem("CMakeLists.txt", "ok", "已存在", "CMake 构建入口正常"))
    else:
        items.append(ProjectHealthItem("CMakeLists.txt", "missing", "缺失", "无法使用 CMake 编译，需先在 CubeMX 选 Toolchain=CMake 生成"))

    presets, _ = read_build_presets(root)
    if presets:
        items.append(ProjectHealthItem("CMakePresets.json", "ok", f"已存在（buildPresets：{', '.join(presets[:4])}）", "F7/CMake Tools 可直接识别 Preset"))
    elif (root / "CMakePresets.json").is_file():
        items.append(ProjectHealthItem("CMakePresets.json", "warning", "存在但未定义 buildPresets", "生成的编译任务将改用 cmake --build build/Debug"))
    else:
        items.append(ProjectHealthItem("CMakePresets.json", "warning", "未发现", "CubeMX 6.11+ 生成 CMake 工程时会附带此文件"))

    cc_found = next((p for p in (root / "build" / "Debug" / "compile_commands.json", root / "build" / "compile_commands.json") if p.is_file()), None)
    if cc_found is not None:
        items.append(ProjectHealthItem("compile_commands.json", "ok", cc_found.relative_to(root).as_posix(), "clangd 可准确解析全部头文件路径与宏定义"))
    else:
        items.append(ProjectHealthItem("compile_commands.json", "warning", "尚未生成（需先执行一次 CMake 配置/编译）", "生成前 clangd 无法补全或跳转 HAL 库头文件；配好后按一次 F7 即可生成"))

    clangd_file = root / ".clangd"
    if clangd_file.is_file():
        txt = clangd_file.read_text(encoding="utf-8", errors="ignore")
        if "Drivers/.*" in txt:
            items.append(ProjectHealthItem(".clangd", "ok", "已配置（含 Drivers/.* 静默）", "打开官方库头文件无假红线"))
        else:
            items.append(ProjectHealthItem(".clangd", "warning", "已存在但未屏蔽 Drivers/.*", "打开 HAL 头文件可能出现孤立头文件假红线，建议更新"))
    else:
        items.append(ProjectHealthItem(".clangd", "missing", "未生成", "勾选「生成 .clangd」可消除 GCC 专用参数与 HAL 假报错"))

    ws = Path(workspace_root) if workspace_root else root
    tasks_file = ws / ".vscode" / "tasks.json"
    launch_file = ws / ".vscode" / "launch.json"
    has_freertos, _ = detect_freertos_and_rtt(root)
    if tasks_file.is_file() and launch_file.is_file():
        l_txt = launch_file.read_text(encoding="utf-8", errors="ignore")
        has_lw = "liveWatch" in l_txt
        if has_freertos and '"rtos"' not in l_txt:
            items.append(ProjectHealthItem(".vscode 调试/烧录配置", "warning", "已存在，但检测到 FreeRTOS 未开启 rtos 线程视图", "勾选「FreeRTOS 线程视图」重新生成后可看全部任务栈水位"))
        else:
            items.append(
                ProjectHealthItem(
                    ".vscode 调试/烧录配置",
                    "ok" if has_lw else "warning",
                    "tasks + launch 已就绪（含 liveWatch）" if has_lw else "已存在，但未开启 liveWatch",
                    "F8 一键编译烧录与 F5 调试正常" if has_lw else "建议更新以开启调试不停机实时变量监控 (liveWatch)",
                )
            )
    else:
        items.append(
            ProjectHealthItem(
                ".vscode 调试/烧录配置",
                "missing",
                f"tasks={'有' if tasks_file.is_file() else '缺'}, launch={'有' if launch_file.is_file() else '缺'}",
                "缺失后无法按 F8 一键烧录或 F5 进入 Cortex-Debug 调试",
            )
        )

    h7_ld = pick_linker_script(root, prefer_keyword="H7")
    if h7_ld is not None and "H7" in h7_ld.name.upper():
        chk = inspect_h7_linker_script(h7_ld)
        if chk.has_ram_d2_section:
            items.append(ProjectHealthItem("STM32H7 .ram_d2", "ok", f"{h7_ld.name} 已包含", "DMA1/DMA2 外设缓冲可放入 RAM_D2 避免传输失败"))
        else:
            items.append(ProjectHealthItem("STM32H7 .ram_d2", "missing", f"{h7_ld.name} 缺失 .ram_d2", "H7 DMA1/2 无法访问 DTCMRAM，可去「Flash/RAM 与 H7 审计」子页一键补入"))
    else:
        items.append(ProjectHealthItem("STM32H7 .ram_d2", "ok", "非 H7 工程，无需此段", "F1/F4/G4 等系列无 DTCMRAM 隔离限制"))
    return items


# ----------------------------------------------------------------------
# 生成
# ----------------------------------------------------------------------
def generate_clangd_for_cmake(
    project_dir: Path | str,
    build_dir: str = "build/Debug",
    backup_mgr: Optional[BackupManager] = None,
) -> Path:
    """为 CubeMX CMake 工程生成 .clangd（含 Drivers/.* 孤立头文件假报错静默规则）。"""
    target = Path(project_dir) / ".clangd"
    content = clangd_yaml(
        compilation_database=build_dir,
        remove_flags=ARM_GCC_ONLY_FLAGS,
        suppress_path_regex="Drivers/.*",
    )
    write_text_with_backup(target, content, backup_mgr, tag="clangd_cmake", description="更新 .clangd 前备份")
    return target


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
    """生成/合并 .vscode/settings.json（保留注释与无关字段；团队共享模式不写任何本机绝对路径）。"""
    layout = resolve_layout(project_dir, workspace_root)
    settings_path = layout.vscode_dir / "settings.json"

    from core.jsonc import read_jsonc_file

    existing = read_jsonc_file(settings_path, default={}) if settings_path.is_file() else {}
    if not isinstance(existing, dict):
        existing = {}

    patch: dict = {
        "cmake.configureOnOpen": True,
        "cmake.generator": "Ninja",
        "cmake.exportCompileCommandsFile": True,
        "cmake.statusbar.advanced": {"debug": {"visibility": "hidden"}, "launch": {"visibility": "hidden"}},
        "editor.inlayHints.enabled": "offUnlessPressed",
        "clangd.arguments": list(CLANGD_BASE_ARGS),
    }

    if layout.is_monorepo:
        src_entry = layout.cwd_var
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

    if not portable_mode:
        if ninja_path:
            cmake_cfg = dict(existing.get("cmake.configureSettings") or {})
            cmake_cfg["CMAKE_MAKE_PROGRAM"] = to_posix(ninja_path)
            patch["cmake.configureSettings"] = cmake_cfg
        if openocd_path:
            patch["cortex-debug.openocdPath"] = to_posix(openocd_path)
        if arm_gcc_bin_dir:
            patch["cortex-debug.armToolchainPath"] = to_posix(arm_gcc_bin_dir)

    merge_settings(settings_path, patch, backup_mgr, tag="stm32_ws_settings")
    return settings_path


def _select_build_preset(project_dir: Path) -> str:
    names, _ = read_build_presets(project_dir)
    if not names:
        return ""
    for n in names:
        if n.lower() == "debug":
            return n
    return names[0]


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
    merge_existing: bool = True,
    backup_mgr: Optional[BackupManager] = None,
) -> tuple[Path, Path]:
    """生成或合并 tasks.json（Build / Rebuild / Flash）与 launch.json（liveWatch + SVD + RTOS/RTT）。

    默认按 label / name 合并，保留用户自己的任务与调试配置。
    """
    if not target_cfg:
        raise ValueError("未能识别 OpenOCD target 脚本，请先填写芯片型号或手动选择 target/*.cfg")
    layout = resolve_layout(project_dir, workspace_root)
    tasks_path = layout.vscode_dir / "tasks.json"
    launch_path = layout.vscode_dir / "launch.json"

    if portable_mode:
        ocd_cmd = "${config:cortex-debug.openocdPath}"
        svd_val = f"${{config:embedded.svdDir}}/{Path(svd_path).name}" if svd_path else ""
    else:
        ocd_cmd = to_posix(openocd_path) if openocd_path else "openocd"
        svd_val = to_posix(svd_path) if svd_path else ""

    elf_rel = elf_rel_path or f"build/Debug/{project_name}.elf"
    preset = _select_build_preset(layout.project_dir)
    build_base = f"cmake --build --preset {preset}" if preset else "cmake --build build/Debug"
    # 工程文件夹移动 / 改名后：删掉记着旧位置的构建目录，按 Preset 在新位置重新配置
    bdir = Path(elf_rel.replace("\\", "/")).parent.as_posix() if "/" in elf_rel.replace("\\", "/") else "build/Debug"
    pre = ps_stale_build_guard(bdir)
    if preset:
        cfg_preset = read_build_presets(layout.project_dir)[1].get(preset, preset)
        pre += f"if (-not (Test-Path -LiteralPath {ps_quote(bdir + '/CMakeCache.txt')})) {{ cmake --preset {ps_quote(cfg_preset)}; if ($LASTEXITCODE -ne 0) {{ return }} }}; "
    build_base = pre + build_base

    prefix = task_prefix.strip()
    if not prefix and layout.is_monorepo:
        prefix = f"{project_name}: "
    elif prefix and not prefix.endswith(" "):
        prefix += " "
    build_label = f"{prefix}Build Debug" if prefix else "CMake: Build Debug"
    rebuild_label = f"{prefix}Rebuild Debug" if prefix else "CMake: Rebuild Debug"
    flash_dap_label = f"{prefix}Flash (OpenOCD DAP-Link)" if prefix else "Flash (OpenOCD DAP-Link)"
    flash_st_label = f"{prefix}Flash (OpenOCD ST-Link)" if prefix else "Flash (OpenOCD ST-Link)"

    cwd = layout.cwd_var
    program = openocd_program_cmd(elf_rel)

    def _flash_task(label: str, iface: str) -> dict:
        return {
            "label": label,
            "type": "process",
            "command": ocd_cmd,
            "args": ["-f", iface, "-f", target_cfg, "-c", program],
            "options": {"cwd": cwd},
            "dependsOn": build_label,
            "presentation": {"echo": False, "clear": False},
            "problemMatcher": [],
            "detail": f"[stm32-toolbox] OpenOCD 烧录 {elf_rel}",
        }

    new_tasks = [
        shell_task(
            build_label,
            ps_build_command(build_base, elf_rel, f"{project_name} Debug 编译"),
            cwd=cwd,
            group={"kind": "build", "isDefault": True},
            problem_matcher=["$gcc"],
            detail="CMake 增量编译",
        ),
        shell_task(
            rebuild_label,
            ps_build_command(f"{build_base} --clean-first", elf_rel, f"{project_name} Debug 全量重编"),
            cwd=cwd,
            problem_matcher=["$gcc"],
            detail="CMake 全量重编",
        ),
        _flash_task(flash_dap_label, "interface/cmsis-dap.cfg"),
        _flash_task(flash_st_label, "interface/stlink.cfg"),
        # 快捷键「编译并烧录」统一调用这个同名任务（HPM 工程里也有），指向默认下载器的烧录任务
        compound_flash_task(flash_st_label if probe_type.lower().startswith("stlink") else flash_dap_label, prefix),
    ]

    def _launch(label: str, iface: str) -> dict:
        entry: dict = {
            "name": f"Debug {project_name} ({label} + OpenOCD)",
            "cwd": cwd,
            "executable": layout.in_project(elf_rel),
            "request": "launch",
            "type": "cortex-debug",
            "runToEntryPoint": "main",
            "servertype": "openocd",
            "configFiles": [iface, target_cfg],
            "liveWatch": {"enabled": True, "samplesPerSecond": 4},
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

    dap = _launch("DAP-Link", "interface/cmsis-dap.cfg")
    stl = _launch("ST-Link", "interface/stlink.cfg")
    configs = [stl, dap] if probe_type.lower().startswith("stlink") else [dap, stl]

    merge_vscode_tasks_file(tasks_path, new_tasks, merge_existing=merge_existing, backup_mgr=backup_mgr)
    merge_vscode_launch_file(launch_path, configs, merge_existing=merge_existing, backup_mgr=backup_mgr)
    return tasks_path, launch_path


# ----------------------------------------------------------------------
# Monorepo 平级共享库上下文切换
# ----------------------------------------------------------------------
def configure_shared_lib_clangd(
    shared_lib_dir: Path | str,
    compile_db_dir: Path | str,
    arch: str = "arm",
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, str]:
    """为平级共享库目录写入极简 .clangd，一键切换参考哪块板子的编译数据库。"""
    lib_dir = Path(shared_lib_dir).resolve()
    db_dir = Path(compile_db_dir).resolve()
    if not lib_dir.is_dir():
        raise FileNotFoundError(f"共享库目录不存在：{lib_dir}")
    if not db_dir.is_dir():
        raise FileNotFoundError(f"目标编译数据库目录不存在：{db_dir}")
    if not (db_dir / "compile_commands.json").is_file():
        raise FileNotFoundError(f"{db_dir} 下没有 compile_commands.json，请先编译该板子一次")
    try:
        rel_db = os.path.relpath(db_dir, lib_dir).replace("\\", "/")
    except ValueError:
        raise ValueError("共享库与编译数据库不在同一磁盘，无法写入相对路径") from None

    removes = RISCV_GCC_ONLY_FLAGS if arch.lower().startswith("riscv") else ARM_GCC_ONLY_FLAGS
    clangd_path = lib_dir / ".clangd"
    write_text_with_backup(
        clangd_path,
        clangd_yaml(compilation_database=rel_db, remove_flags=removes),
        backup_mgr,
        tag="shared_lib_clangd",
        description=f"切换共享库 {lib_dir.name} .clangd 前备份",
    )
    return {"clangd_path": str(clangd_path), "compilation_database": rel_db, "arch": arch}


def read_shared_lib_clangd_target(shared_lib_dir: Path | str) -> str:
    """只读读取共享库目录当前 .clangd 指向的 CompilationDatabase 路径。"""
    p = Path(shared_lib_dir) / ".clangd"
    if not p.is_file():
        return ""
    m = re.search(r"CompilationDatabase:\s*(.+)", p.read_text(encoding="utf-8", errors="ignore"))
    return m.group(1).strip().strip('"').strip("'") if m else ""
