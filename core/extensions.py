"""VS Code 插件读取、嵌入式规则分类、孤儿目录检测与批量装卸模块。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 一键安装的核心全家桶（CMake + clangd + Cortex-Debug 调试全家桶）
RECOMMENDED_BUNDLE: list[tuple[str, str]] = [
    ("llvm-vs-code-extensions.vscode-clangd", "clangd C/C++ 语义补全与跳转引擎"),
    ("ms-vscode.cmake-tools", "CMake Tools 构建与 Preset 管理"),
    ("marus25.cortex-debug", "Cortex-Debug OpenOCD/GDB 嵌入式调试器"),
    ("twxs.cmake", "CMakeLists.txt 语法高亮"),
    ("dan-c-underwood.arm", "ARM 汇编语法支持"),
]

# 内置嵌入式规则表：extension_id (小写) -> (分类, 建议说明)
# 分类值: "recommended" | "conflict" | "redundant" | "normal"
EXTENSION_RULES: dict[str, tuple[str, str]] = {
    "llvm-vs-code-extensions.vscode-clangd": ("recommended", "核心：C/C++ 语义引擎（推荐保留）"),
    "ms-vscode.cmake-tools": ("recommended", "核心：CMake 配置与构建（推荐保留）"),
    "marus25.cortex-debug": ("recommended", "核心：Cortex-M 在线调试与外设视图（推荐保留）"),
    "mcu-debug.debug-tracker-vscode": ("recommended", "Cortex-Debug 官方配套组件（推荐保留）"),
    "mcu-debug.memory-view": ("recommended", "Cortex-Debug 内存查看器（推荐保留）"),
    "mcu-debug.peripheral-viewer": ("recommended", "Cortex-Debug SVD 外设寄存器视图（推荐保留）"),
    "mcu-debug.rtos-views": ("recommended", "Cortex-Debug FreeRTOS 视图（推荐保留）"),
    "twxs.cmake": ("recommended", "CMake 语法高亮（推荐保留）"),
    "dan-c-underwood.arm": ("recommended", "ARM 汇编语法支持（推荐保留）"),
    "ms-vscode.hexeditor": ("recommended", "二进制/Hex 查看器（推荐保留）"),
    "pkief.material-icon-theme": ("recommended", "目录图标主题（推荐保留）"),
    "eclipse-cdt.cdt-gdb-vscode": ("recommended", "先楫 HPM RISC-V GDB 调试适配器（替代 SES 推荐）"),
    # 与 clangd 强冲突
    "ms-vscode.cpptools": ("conflict", "与 clangd 冲突：会抢占 IntelliSense 与跳转，建议卸载"),
    "ms-vscode.cpptools-extension-pack": ("conflict", "与 clangd 冲突：会重新拉起 ms-vscode.cpptools，建议卸载"),
    "ms-vscode.cpptools-themes": ("conflict", "C/C++ Extension Pack 附属主题，可随 cpptools 清理"),
    # 重复冗余 / 易抢工具链
    "stmicroelectronics.stm32-vscode-extension": ("redundant", "重复冗余：自带旧版工具链与独立构建流，易与本方案冲突"),
    "stmicroelectronics.stm32cube-ide-core": ("redundant", "STM32Cube 扩展组件，纯 CMake 流程非必需"),
    "stmicroelectronics.stm32cube-ide-build-cmake": ("redundant", "与 ms-vscode.cmake-tools 功能重叠"),
    "stmicroelectronics.stm32cube-ide-debug-core": ("redundant", "与 marus25.cortex-debug 功能重叠"),
    "stmicroelectronics.stm32cube-ide-debug-stlink-gdbserver": ("redundant", "与 OpenOCD 调试流重叠"),
    "ms-vscode.makefile-tools": ("redundant", "Makefile 扩展：如已完全迁移 CMake 可按需清理"),
    "cl.eide": ("redundant", "Embedded IDE：独立构建体系，若仅用 CMake+clangd 可按需清理"),
    "webfreak.debug": ("redundant", "原生 GDB 调试器，Cortex-M 场景已被 Cortex-Debug 覆盖"),
}


@dataclass
class ExtensionItem:
    ext_id: str
    version: str
    category: str  # "recommended" | "conflict" | "redundant" | "orphan" | "normal"
    note: str
    location: str = ""  # 磁盘绝对路径（主要用于孤儿目录清理）


def classify_extension(ext_id: str) -> tuple[str, str]:
    low = ext_id.lower().strip()
    if low in EXTENSION_RULES:
        return EXTENSION_RULES[low]
    if low.startswith("stmicroelectronics.stm32"):
        return "redundant", "STM32 官方集成扩展组件，与轻量化 CMake+clangd 方案重叠"
    return "normal", "常规插件"


def _run_code_cli(code_cmd: str, args: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
    cmd = ["cmd.exe", "/c", code_cmd, *args] if code_cmd.lower().endswith(".cmd") else [code_cmd, *args]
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
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"执行超时（>{timeout}s）"
    except OSError as exc:
        return -2, "", str(exc)


def list_active_extensions(code_cmd: str) -> list[ExtensionItem]:
    """调用 `code --list-extensions --show-versions` 获取全部激活插件并分类。"""
    if not code_cmd or not Path(code_cmd).is_file():
        return []
    code, out, _ = _run_code_cli(code_cmd, ["--list-extensions", "--show-versions"], timeout=20.0)
    if code != 0 or not out:
        return []

    items: list[ExtensionItem] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or "@" not in line:
            continue
        ext_id, version = line.rsplit("@", 1)
        cat, note = classify_extension(ext_id)
        items.append(ExtensionItem(ext_id=ext_id, version=version, category=cat, note=note))

    order = {"conflict": 0, "redundant": 1, "recommended": 2, "normal": 3}
    items.sort(key=lambda x: (order.get(x.category, 9), x.ext_id.lower()))
    return items


def find_orphan_extension_dirs(extensions_dir: Path | str) -> list[ExtensionItem]:
    """对照 extensions.json 扫描磁盘上未被注册的孤儿插件目录。"""
    ext_root = Path(extensions_dir)
    if not ext_root.is_dir():
        return []

    manifest_file = ext_root / "extensions.json"
    registered_dirs: set[str] = set()
    if manifest_file.is_file():
        try:
            entries = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
            if isinstance(entries, list):
                if len(entries) == 0:
                    # extensions.json 为空数组时极可能是 VS Code 异常重写，拒绝判定孤儿目录以防全量误删
                    return []
                for entry in entries:
                    rel = entry.get("relativeLocation")
                    if rel:
                        registered_dirs.add(os.path.normcase(str(rel).strip("/\\")))
                    loc = entry.get("location")
                    if isinstance(loc, dict):
                        fs_path = loc.get("fsPath") or loc.get("path")
                        if fs_path:
                            registered_dirs.add(os.path.normcase(Path(fs_path).name))
        except (OSError, ValueError):
            # 若 extensions.json 损坏或无法解析，为避免误删，直接返回空列表
            return []
    else:
        return []

    orphans: list[ExtensionItem] = []
    for child in ext_root.iterdir():
        if not child.is_dir():
            continue
        if child.name.startswith("."):
            continue
        if os.path.normcase(child.name) not in registered_dirs:
            orphans.append(
                ExtensionItem(
                    ext_id=child.name,
                    version="孤儿目录",
                    category="orphan",
                    note="未在 extensions.json 中注册的磁盘残留目录，可安全清理",
                    location=str(child.resolve()),
                )
            )
    orphans.sort(key=lambda x: x.ext_id.lower())
    return orphans


def scan_extensions(code_cmd: str, extensions_dir: Path | str) -> list[ExtensionItem]:
    """合并返回全部已激活插件与磁盘孤儿目录。"""
    active = list_active_extensions(code_cmd)
    orphans = find_orphan_extension_dirs(extensions_dir)
    return orphans + active


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        for root, _, files in os.walk(path):
            for fname in files:
                try:
                    total += (Path(root) / fname).stat().st_size
                except OSError:
                    continue
    except OSError:
        return 0
    return total


def compute_extensions_summary(items: list[ExtensionItem]) -> dict[str, object]:
    """统计插件健康汇总：全家桶就绪率、冲突数、冗余数、孤儿目录数及磁盘占用 MB。"""
    active_ids = {i.ext_id.lower() for i in items if i.category != "orphan"}
    bundle_ids = [ext_id.lower() for ext_id, _ in RECOMMENDED_BUNDLE]
    installed_bundle = [b for b in bundle_ids if b in active_ids]
    missing_bundle = [ext_id for ext_id, _ in RECOMMENDED_BUNDLE if ext_id.lower() not in active_ids]

    conflicts = [i for i in items if i.category == "conflict"]
    redundants = [i for i in items if i.category == "redundant"]
    orphans = [i for i in items if i.category == "orphan"]
    orphan_bytes = sum(_dir_size_bytes(Path(o.location)) for o in orphans if o.location)

    return {
        "total": len(items),
        "bundle_installed": len(installed_bundle),
        "bundle_total": len(bundle_ids),
        "missing_bundle": missing_bundle,
        "conflict_count": len(conflicts),
        "redundant_count": len(redundants),
        "orphan_count": len(orphans),
        "orphan_mb": round(orphan_bytes / 1048576.0, 2),
    }


def uninstall_extensions(
    code_cmd: str,
    ext_ids: list[str],
    log_cb: Optional[Callable[[str], None]] = None,
) -> dict[str, tuple[bool, str]]:
    """批量卸载选中的 VS Code 插件。"""
    results: dict[str, tuple[bool, str]] = {}
    for ext_id in ext_ids:
        if log_cb:
            log_cb(f"正在卸载插件：{ext_id} ...")
        code, out, err = _run_code_cli(code_cmd, ["--uninstall-extension", ext_id], timeout=45.0)
        ok = code == 0
        msg = out or err or ("卸载成功" if ok else f"退出码 {code}")
        results[ext_id] = (ok, msg)
        if log_cb:
            log_cb(f"  [{'OK' if ok else 'FAIL'}] {ext_id}: {msg}")
    return results


def install_extensions(
    code_cmd: str,
    ext_ids: list[str],
    log_cb: Optional[Callable[[str], None]] = None,
) -> dict[str, tuple[bool, str]]:
    """批量安装指定 VS Code 插件（例如 CMake + clangd + Cortex-Debug 全家桶）。"""
    results: dict[str, tuple[bool, str]] = {}
    for ext_id in ext_ids:
        if log_cb:
            log_cb(f"正在安装插件：{ext_id} ...")
        code, out, err = _run_code_cli(code_cmd, ["--install-extension", ext_id], timeout=120.0)
        ok = code == 0
        msg = out or err or ("安装成功" if ok else f"退出码 {code}")
        results[ext_id] = (ok, msg)
        if log_cb:
            log_cb(f"  [{'OK' if ok else 'FAIL'}] {ext_id}: {msg}")
    return results


def clean_orphan_dirs(
    extensions_dir: Path | str,
    orphan_paths: list[str],
    log_cb: Optional[Callable[[str], None]] = None,
) -> list[tuple[str, bool, str]]:
    """安全删除指定的孤儿插件目录（严格校验路径位于 extensions_dir 子目录内）。"""
    root_resolved = Path(extensions_dir).resolve()
    results: list[tuple[str, bool, str]] = []
    for raw_path in orphan_paths:
        target = Path(raw_path).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError:
            msg = f"拒绝删除目录外的路径：{target}"
            results.append((str(target), False, msg))
            if log_cb:
                log_cb(f"  [SKIP] {msg}")
            continue

        if target == root_resolved or not target.is_dir():
            results.append((str(target), False, "目录不存在或为根目录"))
            continue

        try:
            shutil.rmtree(target)
            results.append((str(target), True, "已清理"))
            if log_cb:
                log_cb(f"  [OK] 已删除孤儿目录：{target.name}")
        except OSError as exc:
            results.append((str(target), False, str(exc)))
            if log_cb:
                log_cb(f"  [FAIL] 删除失败 {target.name}: {exc}")
    return results
