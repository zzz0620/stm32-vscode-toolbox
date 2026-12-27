"""hpm_sdk CMake 工程的 VS Code 配置：settings / tasks / launch / .clangd 生成与首次 CMake 配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.hpm.sdk import HPM_CHIP_CATALOG, HPM_PROBES, HpmSdkInstallation
from core.hpm.board import (
    HpmBoard,
    HpmOpenocdCfg,
    load_yaml,
    str_list,
    available_build_types,
    default_build_type,
    list_hpm_boards,
    load_build_type_rules,
    resolve_openocd_cfg,
)
from core.keybind import compound_flash_task
from core.proc import run_process
from core.vscode_workspace import (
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
        excluded = str_list(load_yaml(app).get("excluded_targets"))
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
    if single_core and app_yaml.is_file() and isinstance(load_yaml(app_yaml).get("linked_project"), dict):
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
