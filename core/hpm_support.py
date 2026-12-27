"""先楫半导体 HPM6750 等 RISC-V 芯片 sdk_env 探测、VS Code 替代 SES 配置与老 SES (.emProject) 接管。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.hpm_board import (
    HpmBoard,
    HpmOpenocdCfg,
    _load_yaml,
    _str_list,
    available_build_types,
    default_build_type,
    list_hpm_boards,
    load_build_type_rules,
    resolve_openocd_cfg,
)
from core.jsonc import write_json_atomic
from core.keybind import compound_flash_task
from core.paths import hpm_sdk_search_roots, segger_search_roots
from core.proc import run_process
from core.vscode_workspace import (
    CLANGD_BASE_ARGS,
    RISCV_GCC_ONLY_FLAGS,
    clangd_yaml,
    ensure_gitignore_entry,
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


def _find_riscv_gcc(tc_root: Path) -> Optional[Path]:
    """在 toolchains/ 下限深查找 riscv32-unknown-elf-gcc.exe（最多 3 层，避免遍历整个工具链）。"""
    for pattern in ("bin/riscv32-unknown-elf-gcc.exe", "*/bin/riscv32-unknown-elf-gcc.exe", "*/*/bin/riscv32-unknown-elf-gcc.exe"):
        hits = sorted(tc_root.glob(pattern))
        if hits:
            return hits[0]
    return None


def inspect_hpm_sdk_dir(root_dir: Path | str, source: str = "Manual") -> Optional[HpmSdkInstallation]:
    """解析单个先楫 sdk_env 目录，定位 hpm_sdk、RISC-V GCC/GDB 与 HPM OpenOCD。"""
    root = Path(root_dir)
    if not root.is_dir():
        return None
    hpm_sdk = root / "hpm_sdk"
    if not hpm_sdk.is_dir():
        return None

    gcc = _find_riscv_gcc(root / "toolchains") if (root / "toolchains").is_dir() else None
    gcc_exe = str(gcc.resolve()) if gcc else ""
    toolchain_dir = str(gcc.parent.parent.resolve()) if gcc else ""
    bin_dir = gcc.parent if gcc else None

    def _sib(name: str) -> str:
        return str((bin_dir / name).resolve()) if bin_dir and (bin_dir / name).is_file() else ""

    ocd = next((p for p in (root / "tools" / "openocd" / "openocd.exe", root / "tools" / "openocd" / "bin" / "openocd.exe") if p.is_file()), None)
    ninja = next((p for p in (root / "tools" / "ninja" / "ninja.exe", root / "tools" / "ninja" / "bin" / "ninja.exe") if p.is_file()), None)
    scripts = hpm_sdk / "boards" / "openocd"
    return HpmSdkInstallation(
        root_dir=str(root.resolve()),
        version=_read_hpm_version(root),
        hpm_sdk_base=str(hpm_sdk.resolve()),
        toolchain_dir=toolchain_dir,
        gcc_exe=gcc_exe,
        gdb_exe=_sib("riscv32-unknown-elf-gdb.exe"),
        nm_exe=_sib("riscv32-unknown-elf-nm.exe"),
        size_exe=_sib("riscv32-unknown-elf-size.exe"),
        openocd_exe=str(ocd.resolve()) if ocd else "",
        openocd_scripts_dir=str(scripts.resolve()) if scripts.is_dir() else "",
        ninja_exe=str(ninja.resolve()) if ninja else "",
        source=source,
    )


def detect_hpm_sdks(extra_roots: Optional[list[Path | str]] = None) -> list[HpmSdkInstallation]:
    """只读探测本机先楫 sdk_env（HPM_SDK_BASE 环境变量、工具根目录、各固定盘常见目录、PATH 反推）。"""
    candidates: list[tuple[Path, str]] = []
    env_base = os.environ.get("HPM_SDK_BASE", "").strip()
    if env_base:
        p = Path(env_base)
        candidates.append((p.parent if p.name.lower() == "hpm_sdk" else p, "ENV"))
    for er in extra_roots or []:
        candidates.append((Path(er), "Tools Dir"))
    for p in hpm_sdk_search_roots():
        if (p / "hpm_sdk").is_dir():
            candidates.append((p, "Local Scan"))
    for entry in os.environ.get("PATH", "").split(os.pathsep):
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

    def _ver_tuple(v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", v)
        return tuple(int(x) for x in nums) if nums else (0,)

    found.sort(key=lambda x: _ver_tuple(x.version), reverse=True)
    return found


# ----------------------------------------------------------------------
# HPM CMake 工程（hpm_sdk 原生 CMake 流程）
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class HpmTarget:
    board_name: str
    ocd: HpmOpenocdCfg
    board: Optional[HpmBoard] = None  # None 表示旧版内置目录（HPM_CHIP_CATALOG）


def resolve_hpm_target(
    sdk: Optional[HpmSdkInstallation],
    board: "HpmBoard | str",
    probe_label: str = "",
    single_core: bool = True,
) -> HpmTarget:
    """把 UI 选择（SDK 板卡对象 / 板卡名 / 旧版 chip_key）解析成 BOARD 名与 OpenOCD 脚本。

    probe_label 为空或不在 HPM_PROBES 中时，使用板卡 yaml 的 openocd-probe。
    """
    probe_cfg = HPM_PROBES.get(probe_label, "")
    if isinstance(board, str) and board in HPM_CHIP_CATALOG:
        meta = HPM_CHIP_CATALOG[board]
        return HpmTarget(meta["board"], HpmOpenocdCfg(probe_cfg or "probes/cmsis_dap.cfg", meta["soc_cfg"], meta["board_cfg"]))
    if isinstance(board, str):
        if sdk is None:
            raise ValueError(f"未选择 sdk_env，无法解析板卡 {board}")
        hit = next((b for b in list_hpm_boards(sdk.hpm_sdk_base) if b.name == board), None)
        if hit is None:
            raise ValueError(f"在 {sdk.hpm_sdk_base}\\boards 中找不到板卡 {board}")
        board = hit
    scripts = sdk.openocd_scripts_dir if sdk and sdk.openocd_scripts_dir else str(Path(board.board_dir).parent / "openocd")
    return HpmTarget(board.name, resolve_openocd_cfg(board, scripts, probe_cfg, single_core=single_core), board)


def default_hpm_build_type(sdk: HpmSdkInstallation, target: HpmTarget, project_dir: Path | str = "") -> str:
    """与官方 start_gui 相同的默认编译类型（cmd_params.yaml 的 default-type），并避开工程 app.yaml 排除的类型。"""
    if target.board is None:
        return "flash_xip"
    rules = load_build_type_rules(sdk.root_dir)
    excluded: list[str] = []
    app = Path(project_dir) / "app.yaml" if project_dir else None
    if app is not None and app.is_file():
        excluded = _str_list(_load_yaml(app).get("excluded_targets"))
    avail = available_build_types(target.board, rules, sdk.hpm_sdk_base, excluded)
    return default_build_type(target.board, rules, avail)


def _ws_path(layout, abs_path: str) -> str:
    """工作区内的路径写成 ${workspaceFolder}/...，工作区外保持绝对路径。"""
    p = Path(abs_path).resolve()
    try:
        rel = p.relative_to(layout.workspace_dir)
    except ValueError:
        return to_posix(str(p))
    return "${workspaceFolder}" + ("" if str(rel) == "." else "/" + rel.as_posix())


def generate_hpm_vscode_project_config(
    project_dir: Path | str,
    sdk: HpmSdkInstallation,
    chip_key: "HpmBoard | str",
    probe_label: str = "",
    elf_rel_path: str = "build/output/demo.elf",
    workspace_root: Optional[Path | str] = None,
    portable_mode: bool = False,
    merge_existing: bool = True,
    backup_mgr: Optional[BackupManager] = None,
    build_type: str = "",
    cmake_build_type: str = "debug",
    single_core: bool = True,
    secondary_core_dir: Optional[Path | str] = None,
) -> dict[str, str]:
    """为 HPM CMake 工程生成/合并 .vscode/{settings,tasks,launch}.json 与 .clangd。

    - secondary_core_dir：双核工程的 core1 子工程目录；会额外生成「core1: Build」任务（编译后更新 sec_core_img.c），
      并使用 dual-core 的 OpenOCD 脚本；

    - chip_key：SDK 板卡（HpmBoard 或板卡名），也兼容旧版 HPM_CHIP_CATALOG 的键；
    - build_type：HPM_BUILD_TYPE（ram / flash_xip / flash_sdram_xip ...）；为空时按 SDK 默认规则选择。
      必须显式传给 CMake：hpm_sdk 未指定时默认 ram，烧录后掉电重启程序不会运行；
    - portable_mode=True：仓库内只写 ``${config:embedded.*}`` / ``${env:*}`` 占位符，本机路径放在用户全局设置；
    - 默认与已有 tasks/launch 合并，保留用户自己的条目；Monorepo 时写入总仓 .vscode/。
    """
    layout = resolve_layout(project_dir, workspace_root)
    app_yaml = layout.project_dir / "app.yaml"
    if single_core and app_yaml.is_file() and isinstance(_load_yaml(app_yaml).get("linked_project"), dict):
        single_core = False  # 双核例程（core0 自动构建 core1）必须用 dual-core 脚本
    if secondary_core_dir is None:
        # 已有的双核工程（SES 转换生成的 core1/ 子工程）：重新生成配置时自动识别
        for cand in (layout.project_dir / "core1", layout.project_dir / "core1_cmake"):
            cm = cand / "CMakeLists.txt"
            if cm.is_file() and "sec_core_img" in cm.read_text(encoding="utf-8", errors="ignore"):
                secondary_core_dir = cand
                break
    if secondary_core_dir is not None:
        single_core = False
    target = resolve_hpm_target(sdk, chip_key, probe_label, single_core=single_core)
    board_name = target.board_name
    probe_cfg, soc_cfg, board_cfg = target.ocd.probe_cfg, target.ocd.soc_cfg, target.ocd.board_cfg
    build_type = (build_type or default_hpm_build_type(sdk, target, layout.project_dir)).strip().lower()
    cmake_build_type = (cmake_build_type or "debug").strip().lower()
    if cmake_build_type not in ("debug", "release"):
        raise ValueError("cmake_build_type 只能是 debug 或 release")
    custom_board_dir = target.board.board_dir if target.board is not None and target.board.custom else ""
    if custom_board_dir:
        # 工程自带同名板卡目录（新建工程时复制进来的）时以工程里的为准，不指向本机板卡方案库
        own = layout.project_dir / "boards" / target.board_name
        if (own / f"{target.board_name}.yaml").is_file():
            custom_board_dir = str(own)

    if portable_mode:
        sdk_base = "${config:embedded.hpmSdkBase}"
        tc_dir = "${config:embedded.riscvToolchainDir}"
        ocd = "${config:embedded.hpmOpenocdPath}"
        ocd_scripts = "${config:embedded.hpmOpenocdScriptsDir}"
        gdb = "${config:embedded.riscvGdbPath}"
        ninja = "${config:embedded.hpmNinjaPath}"
        cmake_env = {"HPM_SDK_BASE": "${env:HPM_SDK_BASE}", "GNURISCV_TOOLCHAIN_PATH": "${env:GNURISCV_TOOLCHAIN_PATH}"}
        query_driver = "--query-driver=**/riscv32-unknown-elf-gcc*,**/riscv32-unknown-elf-g++*"
    else:
        sdk_base = to_posix(sdk.hpm_sdk_base)
        tc_dir = to_posix(sdk.toolchain_dir)
        ocd = to_posix(sdk.openocd_exe) or "openocd"
        ocd_scripts = to_posix(sdk.openocd_scripts_dir)
        gdb = to_posix(sdk.gdb_exe) or "riscv32-unknown-elf-gdb"
        ninja = to_posix(sdk.ninja_exe) or "ninja"
        cmake_env = {"HPM_SDK_BASE": sdk_base, "GNURISCV_TOOLCHAIN_PATH": tc_dir}
        query_driver = f"--query-driver={tc_dir}/bin/riscv32-unknown-elf-gcc*,{tc_dir}/bin/riscv32-unknown-elf-g++*"
    # hpm_sdk 的 CMake 脚本要调用带 PyYAML 的 Python：优先用 sdk_env 自带的 tools/python3（与官方 start_cmd 一致），
    # 否则会落到系统 Python，队友电脑上没装 PyYAML 就会配置失败
    sdk_python = f"{sdk_base}/../tools/python3" if portable_mode else to_posix(str(Path(sdk.root_dir) / "tools" / "python3"))
    # 双核工程编译 core0 时，hpm_sdk 会用 shell 调用「cmake -GNinja」编译 core1：把 sdk_env 自带的 ninja / cmake 也放进 PATH
    if portable_mode:
        sdk_tools_path = f"{sdk_base}/../tools/ninja;{sdk_base}/../tools/cmake/bin;"
    else:
        root = Path(sdk.root_dir) / "tools"
        sdk_tools_path = "".join(to_posix(str(d)) + ";" for d in (root / "ninja", root / "cmake" / "bin") if d.is_dir())
    cmake_env = {**cmake_env, "PATH": f"{sdk_python};{sdk_tools_path}${{env:PATH}}"}

    settings_path = layout.vscode_dir / "settings.json"
    tasks_path = layout.vscode_dir / "tasks.json"
    launch_path = layout.vscode_dir / "launch.json"
    clangd_path = layout.project_dir / ".clangd"

    build_dir_rel = "build"
    cfg_settings: dict = {
        "BOARD": board_name,
        "HPM_BUILD_TYPE": build_type,
        "CMAKE_BUILD_TYPE": cmake_build_type,
        "CMAKE_EXPORT_COMPILE_COMMANDS": "ON",
    }
    board_search = ""
    if custom_board_dir:
        in_project = Path(custom_board_dir).resolve().parent == (layout.project_dir / "boards").resolve()
        cm = layout.project_dir / "CMakeLists.txt"
        sets_itself = in_project and cm.is_file() and "BOARD_SEARCH_PATH" in cm.read_text(encoding="utf-8", errors="ignore")
        # 工程自带 boards/ 且 CMakeLists 已设置 BOARD_SEARCH_PATH 时不再从命令行传，CMake Tools 与命令行行为一致
        if not sets_itself:
            board_search = _ws_path(layout, str(Path(custom_board_dir).parent))
    if board_search:
        cfg_settings["BOARD_SEARCH_PATH"] = board_search
    settings_patch: dict = {
        "cmake.generator": "Ninja",
        "cmake.configureEnvironment": cmake_env,
        "cmake.configureSettings": cfg_settings,
        "clangd.arguments": [a for a in CLANGD_BASE_ARGS if not a.startswith("--query-driver")] + [query_driver],
        "cmake.statusbar.advanced": {"debug": {"visibility": "hidden"}, "launch": {"visibility": "hidden"}},
    }
    if not portable_mode:
        settings_patch["cmake.configureSettings"]["CMAKE_MAKE_PROGRAM"] = ninja
    if layout.is_monorepo:
        settings_patch["cmake.sourceDirectory"] = layout.cwd_var
        settings_patch["cmake.buildDirectory"] = f"{layout.cwd_var}/{build_dir_rel}"
    else:
        settings_patch["cmake.buildDirectory"] = f"${{workspaceFolder}}/{build_dir_rel}"
    merge_settings(settings_path, settings_patch, backup_mgr, tag="hpm_settings")

    write_text_with_backup(
        clangd_path,
        clangd_yaml(compilation_database=build_dir_rel, add_flags=["--target=riscv32-unknown-elf"], remove_flags=RISCV_GCC_ONLY_FLAGS),
        backup_mgr,
        tag="hpm_clangd",
        description="更新 HPM 工程 .clangd 前备份",
    )

    cwd = layout.cwd_var
    prefix = f"{layout.project_dir.name}: " if layout.is_monorepo else ""
    cfg_label = f"{prefix}HPM: Configure ({board_name}, {build_type})"
    build_label = f"{prefix}HPM: Build"
    flash_label = f"{prefix}HPM: Flash (OpenOCD)"
    ocd_args = ["-s", ocd_scripts]
    if custom_board_dir:
        ocd_args += ["-s", _ws_path(layout, custom_board_dir)]
    ocd_args += ["-f", probe_cfg, "-f", soc_cfg, "-f", board_cfg]

    cmake_defs = [
        f"-DCMAKE_MAKE_PROGRAM={ninja}",
        f"-DBOARD={board_name}",
        f"-DHPM_BUILD_TYPE={build_type}",
        f"-DCMAKE_BUILD_TYPE={cmake_build_type}",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
    ]
    if board_search:
        cmake_defs.append(f"-DBOARD_SEARCH_PATH={board_search}")
    env_prefix = (
        f"$env:HPM_SDK_BASE = {ps_quote(sdk_base)}; "
        f"$env:GNURISCV_TOOLCHAIN_PATH = {ps_quote(tc_dir)}; "
        f"$env:PATH = {ps_quote(sdk_python + ';' + sdk_tools_path)} + $env:PATH; "
    )
    configure_core = f"cmake -G Ninja {' '.join(ps_quote(d) for d in cmake_defs)} -B {build_dir_rel} -S ."
    configure_cmd = env_prefix + configure_core
    # 首次编译（还没有 build.ninja）时先自动配置，新建工程后直接 Ctrl+Shift+B 即可
    build_cmd = (
        env_prefix
        + ps_stale_build_guard(build_dir_rel)
        + f"if (-not (Test-Path -LiteralPath '{build_dir_rel}/build.ninja')) {{ {configure_core}; if ($LASTEXITCODE -ne 0) {{ return }} }}; "
        + f"cmake --build {build_dir_rel}"
    )
    new_tasks = [
        shell_task(cfg_label, configure_cmd, cwd=cwd, detail=f"hpm_sdk CMake 配置（BOARD={board_name}, HPM_BUILD_TYPE={build_type}）"),
        shell_task(
            build_label,
            ps_build_command(build_cmd, elf_rel_path, "HPM 编译", size_unit="KB"),
            cwd=cwd,
            group={"kind": "build", "isDefault": True},
            problem_matcher=["$gcc"],
            detail=f"HPM 增量编译（{build_type}）",
        ),
        {
            "label": flash_label,
            "type": "process",
            "command": ocd,
            "args": [*ocd_args, "-c", openocd_program_cmd(elf_rel_path)],
            "options": {"cwd": cwd},
            "dependsOn": build_label,
            "presentation": {"echo": False, "clear": False},
            "problemMatcher": [],
            "detail": "[stm32-toolbox] HPM OpenOCD 烧录",
        },
        compound_flash_task(flash_label, prefix),
    ]
    if secondary_core_dir is not None:
        c1 = Path(secondary_core_dir).resolve()
        c1_cwd = _ws_path(layout, str(c1))
        c1_defs = [d for d in cmake_defs if not d.startswith(("-DHPM_BUILD_TYPE=", "-DCMAKE_BUILD_TYPE="))]
        c1_cfg = f"cmake -G Ninja {' '.join(ps_quote(d) for d in c1_defs)}"
        if custom_board_dir and not board_search:
            # 相对 core1 目录的板卡路径，运行时再换成绝对路径：工程文件夹移动后仍然有效
            rel_boards = Path(os.path.relpath(Path(custom_board_dir).parent.resolve(), c1)).as_posix()
            c1_cfg += f" ('-DBOARD_SEARCH_PATH=' + (Resolve-Path -LiteralPath {ps_quote(rel_boards)}).Path.Replace('\\', '/'))"
        c1_cfg += " -B build -S ."
        c1_build = (
            env_prefix
            + ps_stale_build_guard("build")
            + f"if (-not (Test-Path -LiteralPath 'build/build.ninja')) {{ {c1_cfg}; if ($LASTEXITCODE -ne 0) {{ return }} }}; "
            + "cmake --build build"
        )
        new_tasks.append(
            shell_task(
                f"{prefix}core1: Build (更新 sec_core_img.c)",
                ps_build_command(c1_build, "build/output/demo.elf", "core1 编译", size_unit="KB"),
                cwd=c1_cwd,
                problem_matcher=["$gcc"],
                detail="编译第二核工程，成功后自动重新生成 core0 使用的 sec_core_img.c；之后再编译 core0",
            )
        )
    launch_cfg = {
        "name": f"Debug {layout.project_dir.name} {board_name} (CDT GDB + HPM OpenOCD)",
        "type": "gdbtarget",
        "request": "launch",
        "program": layout.in_project(elf_rel_path),
        # CDT GDB 只有设置了 imageFileName 才会下载程序（program 只加载符号）：F5 = 编译 + 烧录 + 调试
        "imageAndSymbols": {"imageFileName": layout.in_project(elf_rel_path)},
        "gdb": gdb,
        "initCommands": ["set mem inaccessible-by-default off", "monitor reset halt"],
        "target": {
            "type": "remote",
            "parameters": ["localhost:3333"],
            "server": ocd,
            "serverParameters": ocd_args,
        },
        "preLaunchTask": build_label,
    }
    merge_vscode_tasks_file(tasks_path, new_tasks, merge_existing=merge_existing, backup_mgr=backup_mgr, backup_tag="hpm_tasks")
    merge_vscode_launch_file(launch_path, [launch_cfg], merge_existing=merge_existing, backup_mgr=backup_mgr, backup_tag="hpm_launch")
    return {
        "settings": str(settings_path),
        "clangd": str(clangd_path),
        "tasks": str(tasks_path),
        "launch": str(launch_path),
        "configure_cmd": configure_cmd,
        "build_dir": str(layout.project_dir / build_dir_rel),
        "board": board_name,
        "build_type": build_type,
    }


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


def configure_for_clangd(project_dir: Path | str, files: dict, cancel=None, timeout: float = 300) -> str:
    """新工程生成后立即执行一次 CMake 配置，产出 build/compile_commands.json：
    VS Code 打开时 clangd 就能找到头文件和宏，不会满屏波浪线（不用先编译一次）。返回说明；失败不抛异常。"""
    cmd = files.get("configure_cmd") or ""
    if not cmd:
        return ""
    proj = Path(project_dir)
    r = run_process(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd], timeout=timeout, cancel=cancel, cwd=str(proj))
    cc = Path(files.get("build_dir") or proj / "build") / "compile_commands.json"
    if r.returncode == 0 and cc.is_file():
        return "已执行 CMake 配置并生成 compile_commands.json，VS Code 打开后代码提示 / 跳转直接可用"
    tail = "\n".join((r.stdout + "\n" + r.stderr).strip().splitlines()[-6:])
    return f"[注意] CMake 配置没有成功（退出码 {r.returncode}），VS Code 打开后可能有波浪线，按一次编译（F7）后消失：\n{tail}"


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
