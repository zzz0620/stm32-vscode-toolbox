"""先楫半导体 HPM6750 等 RISC-V 芯片 sdk_env 探测与 VS Code 替代 SES 配置模块。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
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


# ----------------------------------------------------------------------
# 老 SEGGER Embedded Studio (.emProject) 解析与方案 1（compile_commands.json + 极简 .clangd）
# ----------------------------------------------------------------------
@dataclass
class SesInstallation:
    root_dir: str
    embuild_exe: str
    include_dir: str
    version: str = ""

    @property
    def display_label(self) -> str:
        ver = f" v{self.version}" if self.version else ""
        return f"[SES RISC-V{ver}] {self.root_dir}"


@dataclass
class EmProjectInfo:
    emproject_path: str
    project_dir: str
    project_name: str
    device: str
    defines: list[str] = field(default_factory=list)
    include_dirs: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    output_elf_rel: str = ""
    is_andes: bool = False
    openocd_cmdline: str = ""


def detect_ses_installations() -> list[SesInstallation]:
    """只读探测本机 SEGGER Embedded Studio for RISC-V 安装目录（emBuild.exe 与 include）。"""
    roots_to_scan = [
        Path(r"E:\SEGGER"),
        Path(r"E:\Software\SEGGER"),
        Path(r"C:\Program Files\SEGGER"),
        Path(r"C:\Program Files (x86)\SEGGER"),
        Path(r"D:\SEGGER"),
    ]
    found: list[SesInstallation] = []
    seen: set[str] = set()
    for base in roots_to_scan:
        if not base.is_dir():
            continue
        try:
            for embuild in base.rglob("emBuild.exe"):
                ses_root = embuild.parent.parent.resolve()
                key = os.path.normcase(str(ses_root))
                if key in seen:
                    continue
                seen.add(key)
                inc_dir = ses_root / "include"
                m_ver = re.search(r"(\d+\.\d+[a-z]?)", ses_root.name)
                found.append(
                    SesInstallation(
                        root_dir=str(ses_root),
                        embuild_exe=str(embuild.resolve()),
                        include_dir=str(inc_dir.resolve()) if inc_dir.is_dir() else "",
                        version=m_ver.group(1) if m_ver else "",
                    )
                )
        except OSError:
            continue
    # 优先 RISC-V 版
    found.sort(key=lambda s: (0 if "risc-v" in s.root_dir.lower() else 1, s.root_dir.lower()))
    return found


def parse_emproject(emproject_path: Path | str, config_name: str = "Debug") -> EmProjectInfo:
    """解析 SEGGER Embedded Studio .emProject XML，提取源码、头文件路径、宏定义与工具链特征。"""
    emp = Path(emproject_path).resolve()
    if not emp.is_file():
        raise FileNotFoundError(f"未找到 .emProject 文件：{emp}")

    proj_dir = emp.parent
    tree = ET.parse(emp)
    root = tree.getroot()  # <solution>

    proj_elem = root.find("project")
    proj_name = (proj_elem.get("Name") if proj_elem is not None else None) or root.get("Name") or emp.stem

    defines: list[str] = []
    seen_def: set[str] = set()
    include_dirs: list[str] = []
    seen_inc: set[str] = set()
    device = ""
    is_andes = False
    openocd_cmd = ""

    def _collect_cfg(cfg_elem: ET.Element) -> None:
        nonlocal device, is_andes, openocd_cmd
        if cfg_elem.get("target_device_name"):
            device = cfg_elem.get("target_device_name", "")
        if (cfg_elem.get("RISCV_TOOLCHAIN_VARIANT") or "").lower() == "andes":
            is_andes = True
        if cfg_elem.get("gdb_server_command_line") and not openocd_cmd:
            openocd_cmd = cfg_elem.get("gdb_server_command_line", "")

        raw_defs = cfg_elem.get("c_preprocessor_definitions") or ""
        for tok in re.split(r"[;\s]+", raw_defs):
            tok = tok.strip()
            if tok and tok not in seen_def:
                seen_def.add(tok)
                defines.append(tok)

        raw_incs = cfg_elem.get("c_user_include_directories") or ""
        for part in raw_incs.split(";"):
            part = part.strip().replace("\\", "/")
            if not part or "$(" in part:
                continue
            resolved = (proj_dir / part).resolve()
            norm = os.path.normcase(str(resolved))
            if norm not in seen_inc:
                seen_inc.add(norm)
                include_dirs.append(str(resolved).replace("\\", "/"))

    # 收集 solution 级 Common + 目标配置 (Debug/Release)
    for cfg in root.findall("configuration"):
        if cfg.get("Name") in ("Common", config_name):
            _collect_cfg(cfg)
    # 收集 project 级 Common + 目标配置
    if proj_elem is not None:
        for cfg in proj_elem.findall("configuration"):
            if cfg.get("Name") in ("Common", config_name):
                _collect_cfg(cfg)

    # 递归收集全部 C/C++ 源文件
    source_files: list[str] = []
    seen_src: set[str] = set()
    search_root = proj_elem if proj_elem is not None else root
    for f_elem in search_root.findall(".//file"):
        fname = (f_elem.get("file_name") or "").strip().replace("\\", "/")
        if not fname or "$(" in fname:
            continue
        if not fname.lower().endswith((".c", ".cpp", ".cc", ".cxx")):
            continue
        resolved = (proj_dir / fname).resolve()
        if not resolved.is_file():
            continue
        norm = os.path.normcase(str(resolved))
        if norm not in seen_src:
            seen_src.add(norm)
            source_files.append(str(resolved).replace("\\", "/"))

    return EmProjectInfo(
        emproject_path=str(emp),
        project_dir=str(proj_dir),
        project_name=proj_name,
        device=device or "HPM6750",
        defines=defines,
        include_dirs=include_dirs,
        source_files=source_files,
        output_elf_rel=f"Output/{config_name}/Exe/{proj_name}.elf",
        is_andes=is_andes,
        openocd_cmdline=openocd_cmd,
    )


def generate_ses_clangd_and_compile_commands(
    emproject_path: Path | str,
    ses_root_dir: str = "",
    config_name: str = "Debug",
    ensure_gitignore: bool = True,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, object]:
    """方案 1：解析 SES .emProject 生成本机 compile_commands.json + 极简 15 行 .clangd（消除红波浪线）。"""
    info = parse_emproject(emproject_path, config_name=config_name)
    proj_dir = Path(info.project_dir)

    ses_include = ""
    if ses_root_dir and (Path(ses_root_dir) / "include").is_dir():
        ses_include = str((Path(ses_root_dir) / "include").resolve()).replace("\\", "/")
    else:
        detected = detect_ses_installations()
        if detected and detected[0].include_dir:
            ses_include = detected[0].include_dir.replace("\\", "/")

    # 构造与真实 emBuild cc1 一致且 clangd 原生兼容的编译参数
    base_args: list[str] = [
        "riscv32-unknown-elf-gcc",
        "-c",
        "-std=gnu99",
        "--target=riscv32-unknown-elf",
        "-march=rv32imafdc",
        "-mabi=ilp32d",
        "-fno-signed-char",
        "-D__SES_RISCV",
        "-D__SES_VERSION=63000",
        "-D__SEGGER_LINKER",
        "-D__SIZEOF_WCHAR_T=4",
        "-D__HEAP_SIZE__=0x4000",
        "-D__NO_AEABI_ERR__",
    ]
    if ses_include:
        base_args.extend(["-nostdinc", f"-isystem{ses_include}"])
    for d in info.defines:
        base_args.append(f"-D{d}")
    for inc in info.include_dirs:
        base_args.append(f"-I{inc}")

    dir_posix = str(proj_dir.resolve()).replace("\\", "/")
    entries = []
    for src in info.source_files:
        entries.append(
            {
                "directory": dir_posix,
                "file": src,
                "arguments": [*base_args, src],
            }
        )

    cc_path = proj_dir / "compile_commands.json"
    clangd_path = proj_dir / ".clangd"

    if backup_mgr is not None:
        if clangd_path.exists():
            backup_mgr.backup_file(clangd_path, tag="ses_clangd", description="更新极简 .clangd 前备份")
        if cc_path.exists():
            backup_mgr.backup_file(cc_path, tag="ses_compile_commands", description="更新 compile_commands.json 前备份")

    write_json_atomic(cc_path, entries, indent=2)

    # 极简通用 .clangd（可提交 Git，不写死任何本机盘符）
    clangd_text = (
        "CompileFlags:\n"
        "  CompilationDatabase: .\n"
        "  Remove:\n"
        "    - -mcpu=*\n"
        "    - -mext-dsp\n"
        "    - -march=rv32gcxv5\n"
        "---\n"
        "If:\n"
        "  PathMatch: (sdk_support|SDK_Support)/.*\n"
        "Diagnostics:\n"
        '  Suppress: "*"\n'
    )
    clangd_path.write_text(clangd_text, encoding="utf-8")

    # 自动把 compile_commands.json 加入同目录 .gitignore（避免把本机绝对路径提交进仓库）
    gitignore_updated = False
    if ensure_gitignore:
        gi_path = proj_dir / ".gitignore"
        existing_gi = gi_path.read_text(encoding="utf-8", errors="ignore") if gi_path.is_file() else ""
        lines = [ln.strip() for ln in existing_gi.splitlines()]
        if "compile_commands.json" not in lines:
            prefix = "" if (not existing_gi or existing_gi.endswith("\n")) else "\n"
            gi_path.write_text(existing_gi + prefix + "compile_commands.json\n", encoding="utf-8")
            gitignore_updated = True

    return {
        "compile_commands": str(cc_path),
        "clangd": str(clangd_path),
        "source_count": len(entries),
        "include_count": len(info.include_dirs),
        "define_count": len(info.defines),
        "ses_include": ses_include,
        "gitignore_updated": gitignore_updated,
        "info": info,
    }
