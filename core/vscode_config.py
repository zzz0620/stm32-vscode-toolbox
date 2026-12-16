"""VS Code 全局体感配置、Keil F7/F8 快捷键与战队标准预设导入导出模块。

安全约束：
1. 读写 settings.json / keybindings.json 必须兼容 JSONC 注释与尾随逗号。
2. 仅更新用户明确勾选的配置键，严格保留全部原有无关字段（如 claudeCode.* 等）。
3. 每次写入前自动生成 BackupManager 快照。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

from core.backup import BackupManager, read_jsonc_file, write_json_atomic
from core.extensions import RECOMMENDED_BUNDLE


@dataclass
class SettingsOptions:
    apply_clangd: bool = True
    apply_cmake_ninja: bool = True
    apply_cortex_debug: bool = True
    apply_material_icon_fix: bool = True
    apply_disable_auto_guess_encoding: bool = True
    apply_smooth_ui: bool = True
    apply_bracket_color: bool = True
    apply_sticky_scroll: bool = True


@dataclass
class ToolchainPathHints:
    clangd_path: str = ""
    ninja_path: str = ""
    openocd_path: str = ""
    arm_gcc_bin_dir: str = ""


@dataclass
class TeamPreset:
    schema_version: str = "1.0"
    preset_name: str = "STM32-Team-Standard"
    tools_root: str = r"E:\Tools"
    proxy_enabled: bool = False
    proxy_url: str = ""
    probe_type: str = "cmsis-dap"  # "cmsis-dap" | "stlink"
    bind_keil_keys: bool = True
    extensions: list[str] = field(default_factory=lambda: [ext_id for ext_id, _ in RECOMMENDED_BUNDLE])
    settings_options: dict[str, bool] = field(default_factory=lambda: asdict(SettingsOptions()))


def _to_posix(path_str: str) -> str:
    return path_str.replace("\\", "/") if path_str else ""


def build_settings_patch(
    options: SettingsOptions,
    paths: ToolchainPathHints,
    existing_settings: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """根据用户勾选构造待合并的 settings.json 增量补丁（不删除无关字段）。"""
    patch: dict[str, Any] = {}
    existing = existing_settings or {}

    if options.apply_clangd:
        if paths.clangd_path:
            patch["clangd.path"] = _to_posix(paths.clangd_path)
        patch["clangd.arguments"] = [
            "--background-index",
            "--completion-style=detailed",
            "--header-insertion=never",
            "--query-driver=**/*arm-none-eabi-gcc*,**/*gcc*",
            "--compile-commands-dir=${workspaceFolder}/build/Debug",
        ]

    if options.apply_cmake_ninja:
        patch["cmake.configureOnOpen"] = True
        patch["cmake.generator"] = "Ninja"
        if paths.ninja_path:
            # 保留用户原有的 cmake.configureSettings 其他键值
            merged_cfg = dict(existing.get("cmake.configureSettings") or {})
            merged_cfg["CMAKE_MAKE_PROGRAM"] = _to_posix(paths.ninja_path)
            patch["cmake.configureSettings"] = merged_cfg

    if options.apply_cortex_debug:
        if paths.openocd_path:
            patch["cortex-debug.openocdPath"] = _to_posix(paths.openocd_path)
        if paths.arm_gcc_bin_dir:
            patch["cortex-debug.armToolchainPath"] = _to_posix(paths.arm_gcc_bin_dir)

    if options.apply_material_icon_fix:
        patch["material-icon-theme.opacity"] = 1

    if options.apply_disable_auto_guess_encoding:
        patch["files.autoGuessEncoding"] = False

    if options.apply_smooth_ui:
        patch["editor.smoothScrolling"] = True
        patch["workbench.list.smoothScrolling"] = True
        patch["editor.cursorBlinking"] = "smooth"
        patch["editor.cursorSmoothCaretAnimation"] = "on"

    if options.apply_bracket_color:
        patch["editor.bracketPairColorization.enabled"] = True

    if options.apply_sticky_scroll:
        patch["editor.stickyScroll.enabled"] = True

    return patch


def apply_vscode_settings(
    settings_path: Path | str,
    options: SettingsOptions,
    paths: ToolchainPathHints,
    backup_mgr: BackupManager,
) -> tuple[str, list[str]]:
    """安全备份并以 JSONC 容错方式增量写入 VS Code 全局 settings.json。

    返回 (snapshot_id, updated_keys)。
    """
    target = Path(settings_path)
    existing = read_jsonc_file(target, default={})
    if not isinstance(existing, dict):
        raise ValueError(f"settings.json 根节点不是 JSON 对象：{target}")

    snap = backup_mgr.backup_file(target, tag="vscode_settings", description="修改 VS Code settings.json 前自动快照")
    patch = build_settings_patch(options, paths, existing_settings=existing)

    merged = dict(existing)
    merged.update(patch)
    write_json_atomic(target, merged, indent=4)
    return snap.snapshot_id, list(patch.keys())


def apply_keil_keybindings(
    keybindings_path: Path | str,
    probe_type: str,
    backup_mgr: BackupManager,
) -> tuple[str, list[str], list[str]]:
    """绑定 Keil 肌肉记忆快捷键 F7（编译）与 F8（编译并烧录），不覆盖已有冲突绑定。

    返回 (snapshot_id, applied_messages, conflict_messages)。
    """
    target = Path(keybindings_path)
    existing = read_jsonc_file(target, default=[])
    if not isinstance(existing, list):
        raise ValueError(f"keybindings.json 根节点不是 JSON 数组：{target}")

    flash_task_label = (
        "Flash (OpenOCD ST-Link)" if probe_type.lower().startswith("stlink") else "Flash (OpenOCD DAP-Link)"
    )

    desired = [
        {
            "key": "f7",
            "command": "workbench.action.tasks.build",
        },
        {
            "key": "f8",
            "command": "workbench.action.tasks.runTask",
            "args": flash_task_label,
        },
    ]

    snap = backup_mgr.backup_file(target, tag="vscode_keybindings", description="绑定 Keil F7/F8 快捷键前自动快照")
    updated = [dict(item) if isinstance(item, dict) else item for item in existing]
    applied: list[str] = []
    conflicts: list[str] = []

    for rule in desired:
        key_low = rule["key"].lower()
        matching_indices = [
            idx
            for idx, item in enumerate(updated)
            if isinstance(item, dict) and str(item.get("key", "")).strip().lower() == key_low
        ]

        if not matching_indices:
            updated.append(rule)
            desc = f"{rule['key'].upper()} -> {rule['command']}" + (
                f" ({rule['args']})" if "args" in rule else ""
            )
            applied.append(f"新增绑定：{desc}")
            continue

        # 检查是否已存在同命令绑定（安全幂等更新），否则视为用户自定义冲突，绝不覆盖
        same_cmd_idx = None
        for idx in matching_indices:
            if updated[idx].get("command") == rule["command"]:
                same_cmd_idx = idx
                break

        if same_cmd_idx is not None:
            updated[same_cmd_idx] = rule
            desc = f"{rule['key'].upper()} -> {rule['command']}" + (
                f" ({rule['args']})" if "args" in rule else ""
            )
            applied.append(f"更新同类绑定：{desc}")
        else:
            existing_cmds = [str(updated[i].get("command", "")) for i in matching_indices]
            conflicts.append(
                f"跳过 {rule['key'].upper()}：已存在冲突绑定 {', '.join(existing_cmds)}（按安全规则保留原绑定）"
            )

    write_json_atomic(target, updated, indent=4)
    return snap.snapshot_id, applied, conflicts


def export_team_preset(preset: TeamPreset, dest_path: Path | str) -> Path:
    """导出战队标准预设 JSON（不含本机密钥与私密信息）。"""
    p = Path(dest_path)
    write_json_atomic(p, asdict(preset), indent=2)
    return p


def import_team_preset(src_path: Path | str) -> TeamPreset:
    """导入并校验战队标准预设 JSON。"""
    raw = read_jsonc_file(src_path, default={})
    if not isinstance(raw, dict):
        raise ValueError("预设文件格式无效：根节点必须为 JSON 对象")

    default_opts = asdict(SettingsOptions())
    loaded_opts = raw.get("settings_options")
    if isinstance(loaded_opts, dict):
        for k in default_opts:
            if k in loaded_opts:
                default_opts[k] = bool(loaded_opts[k])

    exts = raw.get("extensions")
    if not isinstance(exts, list):
        exts = [ext_id for ext_id, _ in RECOMMENDED_BUNDLE]

    return TeamPreset(
        schema_version=str(raw.get("schema_version") or "1.0"),
        preset_name=str(raw.get("preset_name") or "Imported-Preset"),
        tools_root=str(raw.get("tools_root") or r"E:\Tools"),
        proxy_enabled=bool(raw.get("proxy_enabled", False)),
        proxy_url=str(raw.get("proxy_url") or ""),
        probe_type=str(raw.get("probe_type") or "cmsis-dap"),
        bind_keil_keys=bool(raw.get("bind_keil_keys", True)),
        extensions=[str(x) for x in exts if str(x).strip()],
        settings_options=default_opts,
    )
