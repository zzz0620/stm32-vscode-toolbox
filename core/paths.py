"""统一的路径解析层：程序数据目录、本机固定盘符与工具探测候选根目录。

所有「去哪里找工具 / 把备份放哪」的规则集中在这里，业务代码不再散落本机绝对路径。
可通过环境变量扩展或覆盖：
- ``STM32_TOOLBOX_HOME``：程序数据根目录（备份、日志），默认 ``%LOCALAPPDATA%\\STM32_VSCode_Toolbox``；
- ``STM32_TOOLBOX_TOOL_DIRS``：额外的工具探测目录（以 ``;`` 分隔）；
- ``STM32_TOOLBOX_SDK_DIRS``：额外的先楫 sdk_env 探测目录（以 ``;`` 分隔）。
"""

from __future__ import annotations

import ctypes
import os
import string
from functools import lru_cache
from pathlib import Path
from typing import Iterable

APP_DIR_NAME = "STM32_VSCode_Toolbox"
HOME_ENV = "STM32_TOOLBOX_HOME"
TOOL_DIRS_ENV = "STM32_TOOLBOX_TOOL_DIRS"
SDK_DIRS_ENV = "STM32_TOOLBOX_SDK_DIRS"

_DRIVE_FIXED = 3


def local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))


def roaming_appdata() -> Path:
    return Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))


def app_home() -> Path:
    """程序数据根目录（备份与日志），不依赖程序所在目录是否可写。"""
    override = os.environ.get(HOME_ENV, "").strip()
    return Path(override) if override else local_appdata() / APP_DIR_NAME


def backups_dir() -> Path:
    return app_home() / "backups"


def logs_dir() -> Path:
    return app_home() / "logs"


@lru_cache(maxsize=1)
def fixed_drives() -> tuple[str, ...]:
    """返回本机全部固定磁盘盘符（不含光驱、U 盘与网络盘），如 ('C', 'D')。"""
    if os.name != "nt":
        return ()
    try:
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        mask = k32.GetLogicalDrives()
        found = []
        for idx, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << idx) and k32.GetDriveTypeW(ctypes.c_wchar_p(f"{letter}:\\")) == _DRIVE_FIXED:
                found.append(letter)
        return tuple(found)
    except (AttributeError, OSError):
        return tuple(d for d in "CDEFG" if Path(f"{d}:\\").exists())


def system_drive_letter() -> str:
    return (os.environ.get("SystemDrive") or "C:")[:1].upper()


def data_drives() -> list[str]:
    """除系统盘外的固定磁盘盘符。"""
    sysd = system_drive_letter()
    return [d for d in fixed_drives() if d != sysd]


def default_tools_root() -> str:
    """默认工具根目录：第一个非系统固定盘的 ``X:\\Tools``；只有系统盘时用 ``%LOCALAPPDATA%\\STM32_Tools``。"""
    drives = data_drives()
    if drives:
        return f"{drives[0]}:\\Tools"
    return str(local_appdata() / "STM32_Tools")


def env_dirs(var_name: str) -> list[Path]:
    raw = os.environ.get(var_name, "")
    return [Path(x.strip().strip('"')) for x in raw.split(os.pathsep) if x.strip()]


def program_files_dirs() -> list[Path]:
    cands = [
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramW6432", ""),
        os.environ.get("ProgramFiles(x86)", ""),
    ]
    return unique_paths(Path(c) for c in cands if c)


def drive_subdirs(subdirs: Iterable[str]) -> list[Path]:
    """在每个固定盘根目录下拼接给定子目录（只生成候选，不保证存在）。"""
    subs = list(subdirs)
    return [Path(f"{d}:\\") / s for d in fixed_drives() for s in subs]


def unique_paths(paths: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = os.path.normcase(os.path.normpath(str(p)))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def tool_search_roots() -> list[Path]:
    """补充扫描工具链的候选根目录（PATH 之外）。"""
    roots: list[Path] = [Path(default_tools_root()), local_appdata() / "STM32_Tools"]
    roots += env_dirs(TOOL_DIRS_ENV)
    roots += drive_subdirs(("Tools", "ArmGNU", "Software"))
    roots.append(local_appdata() / "Programs" / "clangd")
    for pf in program_files_dirs():
        roots += [
            pf / "CMake" / "bin",
            pf / "LLVM" / "bin",
            pf / "Arm GNU Toolchain arm-none-eabi",
            pf / "Arm GNU Toolchain",
            pf / "GNU Arm Embedded Toolchain",
        ]
    return unique_paths(roots)


def hpm_sdk_search_roots() -> list[Path]:
    """先楫 sdk_env 的候选根目录。"""
    roots: list[Path] = [Path(default_tools_root()) / "hpm_sdk_env", Path(default_tools_root()) / "sdk_env"]
    roots += env_dirs(SDK_DIRS_ENV)
    roots += drive_subdirs(
        (
            r"Tools\hpm_sdk_env",
            r"Tools\sdk_env",
            "hpm_sdk_env",
            "sdk_env",
            r"Software\hpm_sdk_env",
            r"Software\sdk_env",
        )
    )
    return unique_paths(roots)


def segger_search_roots() -> list[Path]:
    roots = [pf / "SEGGER" for pf in program_files_dirs()]
    roots += drive_subdirs(("SEGGER", r"Software\SEGGER"))
    roots += env_dirs(TOOL_DIRS_ENV)
    return unique_paths(roots)
