"""老 SEGGER Embedded Studio 工程：SES 安装探测、.emProject 解析、方案 1（compile_commands.json + .clangd）与 emBuild 任务。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.hpm.sdk import HpmSdkInstallation
from core.hpm.workspace import resolve_hpm_target
from core.jsonc import write_json_atomic
from core.keybind import compound_flash_task
from core.paths import segger_search_roots
from core.vscode_workspace import (
    clangd_yaml,
    ensure_gitignore_entry,
    merge_vscode_launch_file,
    merge_vscode_tasks_file,
    openocd_program_cmd,
    ps_build_command,
    ps_quote,
    resolve_layout,
    shell_task,
    to_posix,
    write_text_with_backup,
)

# ----------------------------------------------------------------------
# 老 SEGGER Embedded Studio (.emProject)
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
    unresolved_entries: list[str] = field(default_factory=list)


def ses_config_attrs(emp: Path | str, config: str) -> dict[str, str]:
    """合并 solution / project 两级的 Common 与所选配置属性（后者覆盖前者）。"""
    root = ET.parse(emp).getroot()
    out: dict[str, str] = {}
    for el in (root, root.find("project")):
        if el is None:
            continue
        for name in ("Common", config):
            for c in el.findall("configuration"):
                if c.get("Name") == name:
                    out.update(c.attrib)
    return out


def find_ses_main_project(path: Path | str) -> Optional[Path]:
    """目录（或 .emProject 文件）里的 SES 主核工程；目录里有 CMakeLists.txt 时返回 None（按 CMake 模板处理）。"""
    p = Path(path)
    if p.is_file() and p.suffix.lower() == ".emproject":
        return p
    if not p.is_dir() or (p / "CMakeLists.txt").is_file():
        return None
    emps = sorted(p.glob("*.emProject"))
    mains = [e for e in emps if "ram_core1" not in (ses_config_attrs(e, "Debug").get("link_linker_script_file") or "")]
    return (mains or emps or [None])[0]


def detect_ses_installations() -> list[SesInstallation]:
    """只读探测 SEGGER Embedded Studio 安装目录（限 2 层 glob，不递归整个 Program Files）。"""
    found: list[SesInstallation] = []
    seen: set[str] = set()
    for base in segger_search_roots():
        if not base.is_dir():
            continue
        try:
            hits = list(base.glob("bin/emBuild.exe")) + list(base.glob("*/bin/emBuild.exe"))
        except OSError:
            continue
        for embuild in hits:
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
    found.sort(key=lambda s: (0 if "risc-v" in s.root_dir.lower() else 1, s.root_dir.lower()))
    return found


def _parse_macro_attr(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]+", raw or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def parse_emproject(
    emproject_path: Path | str,
    config_name: str = "Debug",
    ses_root_dir: str = "",
) -> EmProjectInfo:
    """解析 SES .emProject：源码、头文件路径、宏定义与工具链特征。

    支持 ``$(ProjectDir)`` ``$(SolutionDir)`` ``$(StudioDir)`` ``$(ProjectName)`` ``$(Configuration)``、
    ``macros=""`` 自定义宏与环境变量；仍无法展开的条目会列入 unresolved_entries，不再静默丢弃。
    """
    emp = Path(emproject_path).resolve()
    if not emp.is_file():
        raise FileNotFoundError(f"未找到 .emProject 文件：{emp}")
    proj_dir = emp.parent
    root = ET.parse(emp).getroot()
    proj_elem = root.find("project")
    proj_name = (proj_elem.get("Name") if proj_elem is not None else None) or root.get("Name") or emp.stem

    macros: dict[str, str] = {
        "ProjectDir": to_posix(str(proj_dir)),
        "SolutionDir": to_posix(str(proj_dir)),
        "ProjectName": proj_name,
        "SolutionName": root.get("Name") or proj_name,
        "Configuration": config_name,
    }
    if ses_root_dir and Path(ses_root_dir).is_dir():
        macros["StudioDir"] = to_posix(str(Path(ses_root_dir).resolve()))

    def _cfgs(elem: Optional[ET.Element]) -> list[ET.Element]:
        if elem is None:
            return []
        return [c for c in elem.findall("configuration") if c.get("Name") in ("Common", config_name)]

    for cfg in _cfgs(root) + _cfgs(proj_elem):
        for k, v in _parse_macro_attr(cfg.get("macros") or "").items():
            macros[k] = v

    unresolved: list[str] = []

    def _expand(raw_path: str) -> str:
        s = raw_path.strip().replace("\\", "/")
        for _ in range(4):
            new = re.sub(r"\$\(([A-Za-z_][A-Za-z0-9_]*)\)", lambda m: macros.get(m.group(1), os.environ.get(m.group(1), m.group(0))), s)
            if new == s:
                break
            s = new
        return s

    def _is_excluded(elem: ET.Element) -> bool:
        for cfg in elem.findall("configuration"):
            if cfg.get("Name") in ("Common", config_name) and (cfg.get("build_exclude_from_build") or "").strip().lower() == "yes":
                return True
        return False

    defines: list[str] = []
    seen_def: set[str] = set()
    include_dirs: list[str] = []
    seen_inc: set[str] = set()
    device = ""
    is_andes = False
    openocd_cmd = ""

    def _collect(cfg_elem: ET.Element) -> None:
        nonlocal device, is_andes, openocd_cmd
        if cfg_elem.get("target_device_name"):
            device = cfg_elem.get("target_device_name", "")
        if (cfg_elem.get("RISCV_TOOLCHAIN_VARIANT") or "").lower() == "andes":
            is_andes = True
        if cfg_elem.get("gdb_server_command_line") and not openocd_cmd:
            openocd_cmd = cfg_elem.get("gdb_server_command_line", "")
        for tok in re.split(r"[;\n]+", cfg_elem.get("c_preprocessor_definitions") or ""):
            tok = tok.strip()
            if tok and tok not in seen_def:
                seen_def.add(tok)
                defines.append(tok)
        for part in re.split(r"[;\n]+", cfg_elem.get("c_user_include_directories") or ""):
            if not part.strip():
                continue
            expanded = _expand(part)
            if "$(" in expanded:
                unresolved.append(f"include: {part.strip()}")
                continue
            p_obj = Path(expanded)
            resolved = p_obj.resolve() if p_obj.is_absolute() else (proj_dir / p_obj).resolve()
            norm = os.path.normcase(str(resolved))
            if norm not in seen_inc:
                seen_inc.add(norm)
                include_dirs.append(to_posix(str(resolved)))

    for cfg in _cfgs(root) + _cfgs(proj_elem):
        _collect(cfg)

    source_files: list[str] = []
    seen_src: set[str] = set()

    def _walk(node: ET.Element) -> None:
        for child in node:
            tag = child.tag.lower()
            if tag == "folder":
                if not _is_excluded(child):
                    _walk(child)
            elif tag == "file":
                if _is_excluded(child):
                    continue
                raw = child.get("file_name") or ""
                fname = _expand(raw)
                if not fname:
                    continue
                if "$(" in fname:
                    unresolved.append(f"source: {raw}")
                    continue
                if not fname.lower().endswith((".c", ".cpp", ".cc", ".cxx")):
                    continue
                p_obj = Path(fname)
                resolved = p_obj.resolve() if p_obj.is_absolute() else (proj_dir / p_obj).resolve()
                if not resolved.is_file():
                    continue
                norm = os.path.normcase(str(resolved))
                if norm not in seen_src:
                    seen_src.add(norm)
                    source_files.append(to_posix(str(resolved)))

    _walk(proj_elem if proj_elem is not None else root)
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
        unresolved_entries=unresolved,
    )


def generate_ses_clangd_and_compile_commands(
    emproject_path: Path | str,
    ses_root_dir: str = "",
    config_name: str = "Debug",
    ensure_gitignore: bool = True,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, object]:
    """方案 1：解析 SES .emProject 生成本机 compile_commands.json + 极简 .clangd。"""
    info = parse_emproject(emproject_path, config_name=config_name, ses_root_dir=ses_root_dir)
    proj_dir = Path(info.project_dir)

    ses_include = ""
    if ses_root_dir and (Path(ses_root_dir) / "include").is_dir():
        ses_include = to_posix(str((Path(ses_root_dir) / "include").resolve()))
    else:
        detected = detect_ses_installations()
        if detected and detected[0].include_dir:
            ses_include = to_posix(detected[0].include_dir)

    common_flags: list[str] = [
        "-c",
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
        common_flags.extend(["-nostdinc", f"-isystem{ses_include}"])
    common_flags += [f"-D{d}" for d in info.defines]
    common_flags += [f"-I{inc}" for inc in info.include_dirs]

    dir_posix = to_posix(str(proj_dir.resolve()))
    entries = []
    for src in info.source_files:
        is_cpp = src.lower().endswith((".cpp", ".cc", ".cxx"))
        entries.append(
            {
                "directory": dir_posix,
                "file": src,
                "arguments": [
                    "riscv32-unknown-elf-g++" if is_cpp else "riscv32-unknown-elf-gcc",
                    "-std=gnu++17" if is_cpp else "-std=gnu99",
                    *common_flags,
                    src,
                ],
            }
        )

    cc_path = proj_dir / "compile_commands.json"
    clangd_path = proj_dir / ".clangd"
    if backup_mgr is not None:
        backup_mgr.backup_file(cc_path, tag="ses_compile_commands", description="更新 compile_commands.json 前备份")
    write_json_atomic(cc_path, entries, indent=2)

    write_text_with_backup(
        clangd_path,
        clangd_yaml(
            compilation_database=".",
            remove_flags=["-mcpu=*", "-mext-dsp", "-march=rv32gcxv5"],
            suppress_path_regex="(sdk_support|SDK_Support)/.*",
        ),
        backup_mgr,
        tag="ses_clangd",
        description="更新极简 .clangd 前备份",
    )

    gitignore_updated = ensure_gitignore_entry(proj_dir, "compile_commands.json", backup_mgr) if ensure_gitignore else False
    return {
        "compile_commands": str(cc_path),
        "clangd": str(clangd_path),
        "source_count": len(entries),
        "include_count": len(info.include_dirs),
        "define_count": len(info.defines),
        "ses_include": ses_include,
        "gitignore_updated": gitignore_updated,
        "unresolved": list(info.unresolved_entries),
        "info": info,
    }


_SES_CFG_RE = re.compile(r'-f\s+(?:"([^"]+?\.cfg)"|(\S+?\.cfg))', re.I)


def ses_openocd_cfgs(cmdline: str) -> tuple[str, str, str]:
    """从 SES 的 gdb_server_command_line 取出 (probes/x.cfg, soc/x.cfg, boards/x.cfg)，相对 boards/openocd；缺的项为空串。

    VS Code 里烧录 / 调试用和 SES 完全相同的三份脚本，行为才一致（例如双核工程用 dual-core 脚本）。
    """
    found = {"probes": "", "soc": "", "boards": ""}
    for quoted, bare in _SES_CFG_RE.findall(cmdline or ""):
        raw = quoted or bare
        parts = raw.replace("\\", "/").split("/")
        # 只看文件名的上一级目录：路径中间的 boards/openocd/ 不能当成板卡脚本
        key = parts[-2].lower() if len(parts) >= 2 else ""
        if key in found and not found[key]:
            found[key] = f"{key}/{parts[-1]}"
    return found["probes"], found["soc"], found["boards"]


def generate_ses_vscode_tasks_and_launch(
    emproject_path: Path | str,
    ses_root_dir: str = "",
    sdk: Optional[HpmSdkInstallation] = None,
    chip_key: str = "HPM6750 (双核 / EVK2)",
    probe_label: str = "CMSIS-DAP / DAPLink",
    config_name: str = "Debug",
    workspace_dir: Optional[Path | str] = None,
    portable_mode: bool = False,
    merge_existing: bool = True,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, str]:
    """为老 SES 工程生成/合并 .vscode/tasks.json 与 launch.json（支持 Monorepo 与团队零硬编码）。"""
    info = parse_emproject(emproject_path, config_name=config_name)
    layout = resolve_layout(info.project_dir, workspace_dir)
    cwd = layout.cwd_var

    if portable_mode:
        embuild_exe = "${config:embedded.seggerEmBuildPath}"
    else:
        embuild_exe = ""
        if ses_root_dir and (Path(ses_root_dir) / "bin" / "emBuild.exe").is_file():
            embuild_exe = to_posix(str((Path(ses_root_dir) / "bin" / "emBuild.exe").resolve()))
        else:
            detected = detect_ses_installations()
            if detected:
                embuild_exe = to_posix(detected[0].embuild_exe)
        embuild_exe = embuild_exe or "emBuild.exe"

    proj_dir = layout.project_dir
    local_ocd = proj_dir / "sdk_support" / "tools" / "openocd" / "openocd.exe"
    local_scripts = proj_dir / "sdk_support" / "boards" / "openocd"
    # 老 SES 工程一般是双核/单核由 .emProject 决定，这里保留 SoC 原始 cfg（不强制切单核）
    tgt = resolve_hpm_target(sdk, chip_key, probe_label, single_core=False)
    probe_cfg, soc_cfg, board_cfg = tgt.ocd.probe_cfg, tgt.ocd.soc_cfg, tgt.ocd.board_cfg
    # 工程自己的 SES 调试命令行写了哪三份脚本就用哪三份（下载器选择框只在命令行没写时生效）
    ses_probe, ses_soc, ses_board = ses_openocd_cfgs(info.openocd_cmdline)
    if ses_soc and ses_board:
        soc_cfg, board_cfg = ses_soc, ses_board
        if ses_probe and not probe_label:
            probe_cfg = ses_probe

    if local_ocd.is_file() and local_scripts.is_dir():
        ocd_exe = f"{cwd}/sdk_support/tools/openocd/openocd.exe"
        ocd_args = ["-s", f"{cwd}/sdk_support/boards/openocd", "-f", probe_cfg, "-f", soc_cfg, "-f", board_cfg]
    elif portable_mode:
        ocd_exe = "${config:embedded.hpmOpenocdPath}"
        ocd_args = ["-s", "${config:embedded.hpmOpenocdScriptsDir}", "-f", probe_cfg, "-f", soc_cfg, "-f", board_cfg]
    elif sdk and sdk.openocd_exe:
        ocd_exe = to_posix(sdk.openocd_exe)
        ocd_args = (["-s", to_posix(sdk.openocd_scripts_dir)] if sdk.openocd_scripts_dir else []) + ["-f", probe_cfg, "-f", soc_cfg, "-f", board_cfg]
    else:
        ocd_exe = "openocd"
        ocd_args = ["-f", probe_cfg, "-f", soc_cfg, "-f", board_cfg]

    gdb_exe = "${config:embedded.riscvGdbPath}" if portable_mode else (to_posix(sdk.gdb_exe) if sdk and sdk.gdb_exe else "riscv32-unknown-elf-gdb")

    emp_name = Path(info.emproject_path).name
    build_label = f"HPM: Build {info.project_name} ({config_name})"
    ses_flash_label = f"HPM: Flash {info.project_name} (OpenOCD)"
    rebuild_label = f"HPM: Rebuild {info.project_name} ({config_name})"

    def _embuild(extra: str) -> str:
        flag = f"{extra} " if extra else ""
        return f"& {ps_quote(embuild_exe)} {flag}-config {ps_quote(config_name)} {ps_quote(emp_name)}"

    new_tasks = [
        shell_task(
            build_label,
            ps_build_command(_embuild(""), info.output_elf_rel, f"{info.project_name} {config_name} 编译", size_unit="MB"),
            cwd=cwd,
            group={"kind": "build", "isDefault": True},
            problem_matcher=["$gcc"],
            detail="SES emBuild 编译",
        ),
        shell_task(
            rebuild_label,
            ps_build_command(_embuild("-rebuild"), info.output_elf_rel, f"{info.project_name} {config_name} 全量重编", size_unit="MB"),
            cwd=cwd,
            problem_matcher=["$gcc"],
            detail="SES emBuild 全量重编",
        ),
        {
            "label": ses_flash_label,
            "type": "process",
            "command": ocd_exe,
            "args": [*ocd_args, "-c", openocd_program_cmd(info.output_elf_rel)],
            "options": {"cwd": cwd},
            "dependsOn": build_label,
            "presentation": {"echo": False, "clear": False},
            "problemMatcher": [],
            "detail": "[stm32-toolbox] HPM OpenOCD 烧录",
        },
        compound_flash_task(ses_flash_label, f"{info.project_name}: " if layout.is_monorepo else ""),
    ]
    new_configs = [
        {
            "name": f"Debug {info.project_name} (CDT GDB + OpenOCD)",
            "type": "gdbtarget",
            "request": "launch",
            "program": layout.in_project(info.output_elf_rel),
            "imageAndSymbols": {"imageFileName": layout.in_project(info.output_elf_rel)},
            "gdb": gdb_exe,
            "initCommands": ["set mem inaccessible-by-default off", "monitor reset halt"],
            "target": {
                "type": "remote",
                "parameters": ["localhost:3333"],
                "server": ocd_exe,
                "serverParameters": ocd_args,
            },
            "preLaunchTask": build_label,
        }
    ]
    tasks_path = layout.vscode_dir / "tasks.json"
    launch_path = layout.vscode_dir / "launch.json"
    merge_vscode_tasks_file(tasks_path, new_tasks, merge_existing=merge_existing, backup_mgr=backup_mgr, backup_tag="ses_tasks")
    merge_vscode_launch_file(launch_path, new_configs, merge_existing=merge_existing, backup_mgr=backup_mgr, backup_tag="ses_launch")
    return {"tasks": str(tasks_path), "launch": str(launch_path)}
