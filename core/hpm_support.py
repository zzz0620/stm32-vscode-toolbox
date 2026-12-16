"""先楫半导体 HPM6750 等 RISC-V 芯片 sdk_env 探测与 VS Code 替代 SES 配置模块。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.backup import BackupManager, read_jsonc_file, write_json_atomic

# 常见先楫芯片与默认 OpenOCD soc / board 脚本映射
HPM_CHIP_CATALOG: dict[str, dict[str, str]] = {
    "HPM6750 (单核 / EVK2)": {
        "board": "hpm6750evk2",
        "soc_cfg": "soc/hpm6750-single-core.cfg",
        "board_cfg": "boards/hpm6750evk2.cfg",
        "desc": "HPM6750 单核模式（推荐日常调试，兼容 EVK2/自定义底板）",
    },
    "HPM6750 (双核 / EVK2)": {
        "board": "hpm6750evk2",
        "soc_cfg": "soc/hpm6750-dual-core.cfg",
        "board_cfg": "boards/hpm6750evk2.cfg",
        "desc": "HPM6750 双核模式（Core0 + Core1 联调）",
    },
    "HPM6750 (EVKMini)": {
        "board": "hpm6750evkmini",
        "soc_cfg": "soc/hpm6750-single-core.cfg",
        "board_cfg": "boards/hpm6750evkmini.cfg",
        "desc": "HPM6750EVKMINI 开发板",
    },
    "HPM5300 / HPM5361": {
        "board": "hpm5300evk",
        "soc_cfg": "soc/hpm5300.cfg",
        "board_cfg": "boards/hpm5300evk.cfg",
        "desc": "HPM5300 高性价比运控系列",
    },
    "HPM6280": {
        "board": "hpm6200evk",
        "soc_cfg": "soc/hpm6280-single-core.cfg",
        "board_cfg": "boards/hpm6200evk.cfg",
        "desc": "HPM6200 工业控制与电机驱动系列",
    },
    "HPM6360": {
        "board": "hpm6300evk",
        "soc_cfg": "soc/hpm6300.cfg",
        "board_cfg": "boards/hpm6300evk.cfg",
        "desc": "HPM6300 高性能单核系列",
    },
    "HPM6800": {
        "board": "hpm6800evk",
        "soc_cfg": "soc/hpm6800.cfg",
        "board_cfg": "boards/hpm6800evk.cfg",
        "desc": "HPM6800 图形显示与多媒体系列",
    },
    "HPM6E00": {
        "board": "hpm6e00evk",
        "soc_cfg": "soc/hpm6e00.cfg",
        "board_cfg": "boards/hpm6e00evk.cfg",
        "desc": "HPM6E00 EtherCAT / 工业以太网系列",
    },
    "HPM6P00": {
        "board": "hpm6p00evk",
        "soc_cfg": "soc/hpm6p00.cfg",
        "board_cfg": "boards/hpm6p00evk.cfg",
        "desc": "HPM6P00 数字电源与高精度运控系列",
    },
}

HPM_PROBES: dict[str, str] = {
    "CMSIS-DAP / DAPLink": "probes/cmsis_dap.cfg",
    "FT2232 (板载调试器)": "probes/ft2232.cfg",
    "J-Link": "probes/jlink.cfg",
}


@dataclass
class HpmSdkInstallation:
    root_dir: str
    version: str
    hpm_sdk_base: str
    toolchain_dir: str
    gcc_exe: str
    gdb_exe: str
    nm_exe: str
    size_exe: str
    openocd_exe: str
    openocd_scripts_dir: str
    ninja_exe: str
    source: str = "Local Scan"

    @property
    def display_label(self) -> str:
        ver = f" v{self.version}" if self.version else ""
        return f"[HPM sdk_env{ver}] {self.root_dir}"


def _read_hpm_version(sdk_env_root: Path) -> str:
    """从 CHANGELOG.md 或 hpm_sdk/VERSION 读取先楫 sdk_env 版本号。"""
    ver_file = sdk_env_root / "hpm_sdk" / "VERSION"
    if ver_file.is_file():
        txt = ver_file.read_text(encoding="utf-8", errors="ignore")
        maj = re.search(r"VERSION_MAJOR\s*=\s*(\d+)", txt)
        min_ = re.search(r"VERSION_MINOR\s*=\s*(\d+)", txt)
        pat = re.search(r"PATCHLEVEL\s*=\s*(\d+)", txt)
        if maj and min_ and pat:
            return f"{maj.group(1)}.{min_.group(1)}.{pat.group(1)}"

    changelog = sdk_env_root / "CHANGELOG.md"
    if changelog.is_file():
        head = changelog.read_text(encoding="utf-8", errors="ignore")[:600]
        m = re.search(r"##\s*\[?([0-9]+\.[0-9]+\.[0-9]+)\]?", head)
        if m:
            return m.group(1)
    return ""


def inspect_hpm_sdk_dir(root_dir: Path | str, source: str = "Manual") -> Optional[HpmSdkInstallation]:
    """解析单个先楫 sdk_env 目录，定位 hpm_sdk、RISC-V GCC/GDB 与 HPM OpenOCD。"""
    root = Path(root_dir)
    if not root.is_dir():
        return None
    hpm_sdk = root / "hpm_sdk"
    if not hpm_sdk.is_dir():
        return None

    # 定位 RISC-V GCC 工具链
    gcc_exe = ""
    toolchain_dir = ""
    tc_root = root / "toolchains"
    if tc_root.is_dir():
        for cand in sorted(tc_root.rglob("riscv32-unknown-elf-gcc.exe")):
            gcc_exe = str(cand.resolve())
            toolchain_dir = str(cand.parent.parent.resolve())
            break

    bin_dir = Path(gcc_exe).parent if gcc_exe else None
    gdb_exe = str((bin_dir / "riscv32-unknown-elf-gdb.exe").resolve()) if bin_dir and (bin_dir / "riscv32-unknown-elf-gdb.exe").is_file() else ""
    nm_exe = str((bin_dir / "riscv32-unknown-elf-nm.exe").resolve()) if bin_dir and (bin_dir / "riscv32-unknown-elf-nm.exe").is_file() else ""
    size_exe = str((bin_dir / "riscv32-unknown-elf-size.exe").resolve()) if bin_dir and (bin_dir / "riscv32-unknown-elf-size.exe").is_file() else ""

    ocd_cands = [
        root / "tools" / "openocd" / "openocd.exe",
        root / "tools" / "openocd" / "bin" / "openocd.exe",
    ]
    openocd_exe = next((str(p.resolve()) for p in ocd_cands if p.is_file()), "")
    openocd_scripts = str((hpm_sdk / "boards" / "openocd").resolve()) if (hpm_sdk / "boards" / "openocd").is_dir() else ""

    ninja_cands = [
        root / "tools" / "ninja" / "ninja.exe",
        root / "tools" / "ninja" / "bin" / "ninja.exe",
    ]
    ninja_exe = next((str(p.resolve()) for p in ninja_cands if p.is_file()), "")

    return HpmSdkInstallation(
        root_dir=str(root.resolve()),
        version=_read_hpm_version(root),
        hpm_sdk_base=str(hpm_sdk.resolve()),
        toolchain_dir=toolchain_dir,
        gcc_exe=gcc_exe,
        gdb_exe=gdb_exe,
        nm_exe=nm_exe,
        size_exe=size_exe,
        openocd_exe=openocd_exe,
        openocd_scripts_dir=openocd_scripts,
        ninja_exe=ninja_exe,
        source=source,
    )


def detect_hpm_sdks(extra_roots: Optional[list[Path | str]] = None) -> list[HpmSdkInstallation]:
    """只读探测本机全部先楫 sdk_env 安装实例（如 E:\\Tools\\hpm_sdk_env 与 E:\\W.PIE-project\\sdk_env）。"""
    candidates: list[tuple[Path, str]] = []

    env_base = os.environ.get("HPM_SDK_BASE", "").strip()
    if env_base:
        p = Path(env_base)
        candidates.append((p.parent if p.name.lower() == "hpm_sdk" else p, "ENV"))

    if extra_roots:
        for er in extra_roots:
            candidates.append((Path(er), "Tools Dir"))

    # 扫描常见目录（优先 E:\Tools\hpm_sdk_env，其次各盘符 sdk_env / hpm_sdk_env）
    fixed_subs = (
        r"Tools\hpm_sdk_env",
        r"Tools\sdk_env",
        "hpm_sdk_env",
        "sdk_env",
        r"W.PIE-project\sdk_env",
        r"Software\hpm_sdk_env",
        r"Software\sdk_env",
    )
    for drive in ("E", "D", "C", "F"):
        d = Path(f"{drive}:\\")
        if not d.exists():
            continue
        for rel in fixed_subs:
            p = d / rel
            if (p / "hpm_sdk").is_dir():
                candidates.append((p, "Local Scan"))

    # 从 PATH 中的 openocd 向上推回 sdk_env
    for entry in os.environ.get("PATH", "").split(";"):
        ep = Path(entry.strip().strip('"'))
        if ep.name.lower() == "openocd" and (ep.parent.parent / "hpm_sdk").is_dir():
            candidates.append((ep.parent.parent, "PATH"))

    found: list[HpmSdkInstallation] = []
    seen: set[str] = set()
    for cand, src in candidates:
        inst = inspect_hpm_sdk_dir(cand, source=src)
        if inst is None:
            continue
        key = os.path.normcase(inst.root_dir)
        if key not in seen:
            seen.add(key)
            found.append(inst)

    # 版本号从高到低排序，E:\Tools\ 下的新装 SDK 优先
    def _ver_tuple(v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", v)
        return tuple(int(x) for x in nums) if nums else (0,)

    found.sort(key=lambda x: (_ver_tuple(x.version), "tools" in x.root_dir.lower()), reverse=True)
    return found


def generate_hpm_vscode_project_config(
    project_dir: Path | str,
    sdk: HpmSdkInstallation,
    chip_key: str,
    probe_label: str = "CMSIS-DAP / DAPLink",
    elf_rel_path: str = "build/output/demo.elf",
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, str]:
    """为先楫 HPM6750 等工程生成工程级 VS Code 配置（替代 SEGGER Embedded Studio，与 STM32 完全隔离）。"""
    root = Path(project_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"HPM 工程目录不存在：{root}")

    chip_meta = HPM_CHIP_CATALOG.get(chip_key) or next(iter(HPM_CHIP_CATALOG.values()))
    probe_cfg = HPM_PROBES.get(probe_label, "probes/cmsis_dap.cfg")
    board_name = chip_meta["board"]
    soc_cfg = chip_meta["soc_cfg"]
    board_cfg = chip_meta["board_cfg"]

    vscode_dir = root / ".vscode"
    vscode_dir.mkdir(parents=True, exist_ok=True)

    settings_path = vscode_dir / "settings.json"
    tasks_path = vscode_dir / "tasks.json"
    launch_path = vscode_dir / "launch.json"
    clangd_path = root / ".clangd"

    if backup_mgr is not None:
        for p, tag in (
            (settings_path, "hpm_settings"),
            (tasks_path, "hpm_tasks"),
            (launch_path, "hpm_launch"),
            (clangd_path, "hpm_clangd"),
        ):
            if p.exists():
                backup_mgr.backup_file(p, tag=tag, description=f"覆盖 HPM 工程 {p.name} 前备份")

    hpm_sdk_posix = sdk.hpm_sdk_base.replace("\\", "/")
    tc_posix = sdk.toolchain_dir.replace("\\", "/")
    ocd_posix = sdk.openocd_exe.replace("\\", "/") if sdk.openocd_exe else "openocd"
    ocd_scripts_posix = sdk.openocd_scripts_dir.replace("\\", "/")
    gdb_posix = sdk.gdb_exe.replace("\\", "/") if sdk.gdb_exe else "riscv32-unknown-elf-gdb"
    ninja_posix = sdk.ninja_exe.replace("\\", "/") if sdk.ninja_exe else "ninja"

    # 1. 工程级 .vscode/settings.json（绝不污染全局 STM32 配置）
    existing_ws = read_jsonc_file(settings_path, default={})
    if not isinstance(existing_ws, dict):
        existing_ws = {}
    existing_ws.update(
        {
            "cmake.generator": "Ninja",
            "cmake.buildDirectory": "${workspaceFolder}/build",
            "cmake.configureEnvironment": {
                "HPM_SDK_BASE": hpm_sdk_posix,
                "GNURISCV_TOOLCHAIN_PATH": tc_posix,
            },
            "cmake.configureSettings": {
                "BOARD": board_name,
                "CMAKE_EXPORT_COMPILE_COMMANDS": "ON",
                "CMAKE_MAKE_PROGRAM": ninja_posix,
            },
            "clangd.arguments": [
                "--background-index",
                "--completion-style=detailed",
                "--header-insertion=never",
                f"--query-driver={tc_posix}/bin/riscv32-unknown-elf-gcc*",
                "--compile-commands-dir=${workspaceFolder}/build",
            ],
        }
    )
    write_json_atomic(settings_path, existing_ws, indent=2)

    # 2. 根目录 .clangd（屏蔽 RISC-V GCC 专用扩展参数误报）
    clangd_content = (
        "CompileFlags:\n"
        "  CompilationDatabase: build\n"
        "  Remove:\n"
        "    - -mabi=*\n"
        "    - -march=*\n"
        "    - -mcmodel=*\n"
        "    - -fcyclomatic-complexity\n"
        "  Add:\n"
        "    - --target=riscv32-unknown-elf\n"
    )
    clangd_path.write_text(clangd_content, encoding="utf-8")

    # 3. .vscode/tasks.json（HPM CMake 配置 / 编译 / 烧录 / 启动 OpenOCD 服务）
    ocd_common_args = [
        "-s",
        ocd_scripts_posix,
        "-f",
        probe_cfg,
        "-f",
        soc_cfg,
        "-f",
        board_cfg,
    ]
    tasks_data = {
        "version": "2.0.0",
        "tasks": [
            {
                "label": f"HPM: Configure ({board_name})",
                "type": "shell",
                "command": "cmake",
                "args": [
                    "-GNinja",
                    f"-DBOARD={board_name}",
                    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
                    "-B",
                    "build",
                    "-S",
                    ".",
                ],
                "options": {
                    "env": {
                        "HPM_SDK_BASE": hpm_sdk_posix,
                        "GNURISCV_TOOLCHAIN_PATH": tc_posix,
                    }
                },
                "problemMatcher": [],
            },
            {
                "label": "HPM: Build",
                "type": "shell",
                "command": "cmake",
                "args": ["--build", "build"],
                "group": {"kind": "build", "isDefault": True},
                "problemMatcher": ["$gcc"],
            },
            {
                "label": "HPM: Flash (OpenOCD)",
                "type": "shell",
                "dependsOn": "HPM: Build",
                "command": ocd_posix,
                "args": [
                    *ocd_common_args,
                    "-c",
                    f"program {elf_rel_path} verify reset exit",
                ],
                "problemMatcher": [],
            },
            {
                "label": "HPM: Start OpenOCD GDB Server",
                "type": "shell",
                "isBackground": True,
                "command": ocd_posix,
                "args": ocd_common_args,
                "problemMatcher": [],
            },
        ],
    }
    write_json_atomic(tasks_path, tasks_data, indent=2)

    # 4. .vscode/launch.json（支持 eclipse-cdt.gdb-debug 与原生 GDB 远程调试）
    launch_data = {
        "version": "0.2.0",
        "configurations": [
            {
                "name": f"Debug {chip_key} (CDT GDB + HPM OpenOCD)",
                "type": "gdbtarget",
                "request": "launch",
                "program": f"${{workspaceFolder}}/{elf_rel_path}",
                "gdb": gdb_posix,
                "initCommands": [
                    "set mem inaccessible-by-default off",
                    "monitor reset halt",
                ],
                "target": {
                    "type": "remote",
                    "parameters": ["localhost:3333"],
                    "server": ocd_posix,
                    "serverParameters": ocd_common_args,
                },
                "preLaunchTask": "HPM: Build",
            }
        ],
    }
    write_json_atomic(launch_path, launch_data, indent=2)

    return {
        "settings": str(settings_path),
        "clangd": str(clangd_path),
        "tasks": str(tasks_path),
        "launch": str(launch_path),
    }
