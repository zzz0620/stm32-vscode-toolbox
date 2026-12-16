"""VS Code 插件读取、嵌入式规则分类、孤儿目录检测与批量装卸模块。"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from core.paths import roaming_appdata
from core.proc import CancelToken, check_cancel, run_process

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


def _run_code_cli(
    code_cmd: str,
    args: list[str],
    timeout: float = 60.0,
    cancel: Optional[CancelToken] = None,
) -> tuple[int, str, str]:
    cmd = ["cmd.exe", "/c", code_cmd, *args] if code_cmd.lower().endswith(".cmd") else [code_cmd, *args]
    res = run_process(cmd, timeout=timeout, cancel=cancel)
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def list_active_extensions(code_cmd: str, cancel: Optional[CancelToken] = None) -> list[ExtensionItem]:
    """调用 `code --list-extensions --show-versions` 获取默认配置文件中激活的插件并分类。"""
    if not code_cmd or not Path(code_cmd).is_file():
        return []
    code, out, _ = _run_code_cli(code_cmd, ["--list-extensions", "--show-versions"], timeout=20.0, cancel=cancel)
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


def default_profile_manifests() -> list[Path]:
    """VS Code「配置文件 (Profiles)」各自的 extensions.json（非默认配置文件的插件只登记在这里）。"""
    profiles_root = roaming_appdata() / "Code" / "User" / "profiles"
    if not profiles_root.is_dir():
        return []
    return sorted(p / "extensions.json" for p in profiles_root.iterdir() if (p / "extensions.json").is_file())


def _registered_dirs_from_manifest(manifest_file: Path) -> Optional[set[str]]:
    """解析一个 extensions.json；返回登记的目录名集合，解析失败返回 None。"""
    try:
        entries = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list):
        return None
    names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rel = entry.get("relativeLocation")
        if rel:
            names.add(os.path.normcase(str(rel).strip("/\\")))
        loc = entry.get("location")
        if isinstance(loc, dict):
            fs_path = loc.get("fsPath") or loc.get("path")
            if fs_path:
                names.add(os.path.normcase(Path(str(fs_path)).name))
    return names


def find_orphan_extension_dirs(
    extensions_dir: Path | str,
    profile_manifests: Optional[Iterable[Path | str]] = None,
) -> list[ExtensionItem]:
    """对照默认 extensions.json 与全部 Profiles 的 extensions.json，扫描磁盘上未被任何配置登记的插件目录。

    安全规则：主清单缺失、损坏或为空数组，或任一 Profile 清单损坏时，一律不判定孤儿，防止误删。
    """
    ext_root = Path(extensions_dir)
    manifest_file = ext_root / "extensions.json"
    if not ext_root.is_dir() or not manifest_file.is_file():
        return []
    main_names = _registered_dirs_from_manifest(manifest_file)
    if not main_names:
        # 清单损坏或为空数组：极可能是 VS Code 正在重写，拒绝判定以防全量误删
        return []
    registered_dirs = set(main_names)
    manifests = default_profile_manifests() if profile_manifests is None else [Path(m) for m in profile_manifests]
    for pm in manifests:
        names = _registered_dirs_from_manifest(Path(pm))
        if names is None:
            return []
        registered_dirs |= names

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
                    note="默认配置与全部 Profiles 的 extensions.json 均未登记的磁盘残留目录",
                    location=str(child.resolve()),
                )
            )
    orphans.sort(key=lambda x: x.ext_id.lower())
    return orphans


def scan_extensions(code_cmd: str, extensions_dir: Path | str, cancel: Optional[CancelToken] = None) -> list[ExtensionItem]:
    """合并返回全部已激活插件与磁盘孤儿目录。"""
    active = list_active_extensions(code_cmd, cancel=cancel)
    check_cancel(cancel)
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
    cancel: Optional[CancelToken] = None,
) -> dict[str, tuple[bool, str]]:
    """批量卸载选中的 VS Code 插件。"""
    results: dict[str, tuple[bool, str]] = {}
    for ext_id in ext_ids:
        check_cancel(cancel)
        if log_cb:
            log_cb(f"正在卸载插件：{ext_id} ...")
        code, out, err = _run_code_cli(code_cmd, ["--uninstall-extension", ext_id], timeout=45.0, cancel=cancel)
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
    cancel: Optional[CancelToken] = None,
) -> dict[str, tuple[bool, str]]:
    """批量安装指定 VS Code 插件（例如 CMake + clangd + Cortex-Debug 全家桶）。"""
    results: dict[str, tuple[bool, str]] = {}
    for ext_id in ext_ids:
        check_cancel(cancel)
        if log_cb:
            log_cb(f"正在安装插件：{ext_id} ...")
        code, out, err = _run_code_cli(code_cmd, ["--install-extension", ext_id], timeout=120.0, cancel=cancel)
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
    cancel: Optional[CancelToken] = None,
    profile_manifests: Optional[Iterable[Path | str]] = None,
) -> list[tuple[str, bool, str]]:
    """安全删除指定的孤儿插件目录。

    删除前重新扫描一次：只删除「此刻仍是孤儿」且位于 extensions_dir 直接子目录内的路径，
    防止扫描后用户在 VS Code 里新装/切换配置文件导致误删。
    """
    root_resolved = Path(extensions_dir).resolve()
    still_orphan = {
        os.path.normcase(str(Path(o.location).resolve()))
        for o in find_orphan_extension_dirs(extensions_dir, profile_manifests=profile_manifests)
    }
    results: list[tuple[str, bool, str]] = []
    for raw_path in orphan_paths:
        check_cancel(cancel)
        target = Path(raw_path).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError:
            msg = f"拒绝删除目录外的路径：{target}"
            results.append((str(target), False, msg))
            if log_cb:
                log_cb(f"  [SKIP] {msg}")
            continue

        if target == root_resolved or not target.is_dir() or target.parent != root_resolved:
            results.append((str(target), False, "目录不存在、为根目录或不是插件目录的直接子目录"))
            continue
        if os.path.normcase(str(target)) not in still_orphan:
            msg = f"已跳过：{target.name} 现已被 VS Code 登记（可能刚安装或属于某个 Profile）"
            results.append((str(target), False, msg))
            if log_cb:
                log_cb(f"  [SKIP] {msg}")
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
