"""HPM 各模块共用的小工具：复制 / 扫描时跳过的目录、SDK 头文件判断、git 调用。

以前这些常量在 board / board_lib / project / ses_convert / teamlib 里各写一份且内容不一致，
导致「扫描时跳过、复制时却带上」这类行为差异，现在统一放在这里。
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable, Iterable

from core.proc import run_process

# 复制工程 / 战队库时不带走的目录：版本库、构建产物、编辑器缓存
SKIP_DIRS = frozenset({".git", "build", "Output", ".cache", "__pycache__", ".vscode"})
# 扫描板卡目录时额外跳过的目录（只读遍历，跳过越多越快）
SCAN_SKIP_DIRS = SKIP_DIRS | {"node_modules", "doc", "docs"}
# hpm_sdk 构建目录：<board>_flash_xip_debug、<board>_ram_release 等
BUILD_DIR_RE = re.compile(r".+_(flash|ram)\w*_(debug|release)$", re.I)

# 判断 #include "xxx.h" 是不是 SDK / 标准库头文件（小写比较）
SDK_HEADER_PREFIXES = (
    "hpm_", "board", "pinmux", "clock", "std", "math", "string", "assert",
    "riscv_", "usb", "usbd_", "ff", "lwip", "freertos",
)
RTOS_HEADERS = frozenset({"freertos.h", "task.h", "queue.h", "semphr.h", "timers.h", "event_groups.h"})


def is_build_dir(name: str) -> bool:
    return name in SKIP_DIRS or bool(BUILD_DIR_RE.match(name))


def is_sdk_header(name: str) -> bool:
    low = name.lower()
    return low in RTOS_HEADERS or low.startswith(SDK_HEADER_PREFIXES)


def copy_ignore(extra: Iterable[str] = (), keep_git: bool = False) -> Callable[[str, list[str]], set[str]]:
    """shutil.copytree 的 ignore 回调：跳过 SKIP_DIRS 与 hpm_sdk 构建目录。"""
    skip = (set(SKIP_DIRS) | set(extra)) - ({".git"} if keep_git else set())

    def ignore(_d: str, names: list[str]) -> set[str]:
        return {n for n in names if n in skip or BUILD_DIR_RE.match(n)}

    return ignore


def copy_tree(src: Path, dst: Path, extra_skip: Iterable[str] = ()) -> None:
    shutil.copytree(src, dst, ignore=copy_ignore(extra_skip), dirs_exist_ok=True)


def git(args: list[str], cwd: Path | str, timeout: float = 60) -> tuple[int, str]:
    """运行 git，返回 (退出码, 输出)；输出优先 stdout，为空时取 stderr。"""
    r = run_process(["git", *args], timeout=timeout, cwd=str(cwd))
    return r.returncode, (r.stdout or "").strip() or (r.stderr or "").strip()


def git_out(args: list[str], cwd: Path | str, timeout: float = 15) -> str:
    """运行 git，成功时返回 stdout，失败返回空串。"""
    rc, out = git(args, cwd, timeout)
    return out if rc == 0 else ""


def git_available() -> bool:
    try:
        return run_process(["git", "--version"], timeout=10).returncode == 0
    except Exception:  # noqa: BLE001
        return False


__all__ = [
    "BUILD_DIR_RE",
    "RTOS_HEADERS",
    "SCAN_SKIP_DIRS",
    "SDK_HEADER_PREFIXES",
    "SKIP_DIRS",
    "copy_ignore",
    "copy_tree",
    "git",
    "git_available",
    "git_out",
    "is_build_dir",
    "is_sdk_header",
]
