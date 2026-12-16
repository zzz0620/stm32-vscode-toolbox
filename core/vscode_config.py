"""VS Code 全局体感配置、Keil F7/F8 快捷键与战队标准预设导入导出模块。

安全约束：
1. 读写 settings.json / keybindings.json 兼容 JSONC 注释与尾随逗号，并原位修改以保留注释与排版；
   结构过于特殊无法原位修改时才整文件重写，并在返回值与预览中明确提示。
2. 仅更新用户明确勾选的配置键，严格保留全部原有无关字段（如 claudeCode.* 等）。
3. 每次写入前自动生成 BackupManager 快照。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

from core.backup import BackupManager
from core.extensions import RECOMMENDED_BUNDLE
from core.jsonc import (
    merge_jsonc_array_file,
    merge_jsonc_object_file,
    preview_object_merge,
    read_jsonc_file,
    write_json_atomic,
)
from core.paths import default_tools_root
from core.vscode_workspace import CLANGD_BASE_ARGS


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
    apply_inlay_hints_on_hold: bool = True
    apply_hide_cmake_launch_buttons: bool = True
    apply_embedded_path_vars: bool = True


@dataclass
class ToolchainPathHints:
    clangd_path: str = ""
    ninja_path: str = ""
    openocd_path: str = ""
    arm_gcc_bin_dir: str = ""
    segger_embuild_path: str = ""
    riscv_gdb_path: str = ""
    default_svd_path: str = ""
    svd_dir: str = ""
    hpm_openocd_path: str = ""
    hpm_openocd_scripts_dir: str = ""
    hpm_sdk_base: str = ""
    riscv_toolchain_dir: str = ""
    hpm_ninja_path: str = ""


@dataclass
class TeamPreset:
    schema_version: str = "1.0"
    preset_name: str = "STM32-Team-Standard"
    tools_root: str = field(default_factory=default_tools_root)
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
        # 不再写全局 --compile-commands-dir，统一由各工程目录 .clangd 内的 CompilationDatabase 自治（兼容多板 Monorepo）
        patch["clangd.arguments"] = list(CLANGD_BASE_ARGS)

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

    if options.apply_inlay_hints_on_hold:
        patch["editor.inlayHints.enabled"] = "offUnlessPressed"

    if options.apply_hide_cmake_launch_buttons:
        patch["cmake.statusbar.advanced"] = {
            "debug": {"visibility": "hidden"},
            "launch": {"visibility": "hidden"},
        }

    if options.apply_embedded_path_vars:
        if paths.segger_embuild_path:
            patch["embedded.seggerEmBuildPath"] = _to_posix(paths.segger_embuild_path)
        if paths.riscv_gdb_path:
            patch["embedded.riscvGdbPath"] = _to_posix(paths.riscv_gdb_path)
        if paths.default_svd_path:
            patch["embedded.defaultSvdPath"] = _to_posix(paths.default_svd_path)
        if paths.svd_dir:
            patch["embedded.svdDir"] = _to_posix(paths.svd_dir)
        elif paths.default_svd_path:
            patch["embedded.svdDir"] = _to_posix(str(Path(paths.default_svd_path).parent))
        if paths.hpm_openocd_path:
            patch["embedded.hpmOpenocdPath"] = _to_posix(paths.hpm_openocd_path)
        if paths.hpm_openocd_scripts_dir:
            patch["embedded.hpmOpenocdScriptsDir"] = _to_posix(paths.hpm_openocd_scripts_dir)
        if paths.hpm_sdk_base:
            patch["embedded.hpmSdkBase"] = _to_posix(paths.hpm_sdk_base)
        if paths.riscv_toolchain_dir:
            patch["embedded.riscvToolchainDir"] = _to_posix(paths.riscv_toolchain_dir)
        if paths.hpm_ninja_path:
            patch["embedded.hpmNinjaPath"] = _to_posix(paths.hpm_ninja_path)

    return patch


# 每项体感配置的「人话标题 + 带来的实际改变」元数据
SETTINGS_OPTION_META: list[tuple[str, str, str]] = [
    (
        "apply_clangd",
        "clangd 嵌入式语义引擎与参数",
        "效果：毫秒级跳转 HAL 库与结构体成员、禁止自动乱插头文件、消除跨编译器红线误报",
    ),
    (
        "apply_cmake_ninja",
        "CMake 自动配置 + Ninja 多核构建",
        "效果：打开工程自动识别 Preset，增量编译提速 3~5 倍，不再每次手动选生成器",
    ),
    (
        "apply_cortex_debug",
        "Cortex-Debug 绑定完整版 OpenOCD 与 Arm 工具链",
        "效果：按 F5 在线调试直连完整版 OpenOCD，彻底绕开系统 PATH 中裁剪版 OpenOCD 冲突",
    ),
    (
        "apply_material_icon_fix",
        "修复文件夹图标发灰 (material-icon-theme.opacity = 1)",
        "效果：解决部分主题下左侧工程目录图标半透明发暗的问题",
    ),
    (
        "apply_disable_auto_guess_encoding",
        "关闭自动猜编码 (files.autoGuessEncoding = false)",
        "效果：防止 VS Code 把 UTF-8/GBK 中文注释误判编码导致打开整文件乱码",
    ),
    (
        "apply_smooth_ui",
        "开启丝滑滚动与丝滑光标动画",
        "效果：长代码文件滚动与移动光标更跟手，视觉定位更清晰",
    ),
    (
        "apply_bracket_color",
        "开启彩色括号配对",
        "效果：多层嵌套 if / while / 结构体初始化块按颜色配对，一眼看清作用域",
    ),
    (
        "apply_sticky_scroll",
        "开启函数粘性吸顶栏 (editor.stickyScroll)",
        "效果：浏览长函数或中断回调时，编辑器顶部始终固定显示当前所在函数签名",
    ),
    (
        "apply_inlay_hints_on_hold",
        "灰色形参提示默认隐藏，按住 Ctrl+Alt 显示 (inlayHints)",
        "效果：平时隐藏 clangd 灰底形参名保持代码整洁，需要核对多参数顺序时按住 Ctrl+Alt 瞬间浮现",
    ),
    (
        "apply_hide_cmake_launch_buttons",
        "隐藏 CMake 底栏运行(▶)/调试按钮，防误执行 .elf",
        "效果：避免误点 CMake 状态栏的本机运行按钮导致 PowerShell 尝试直接执行交叉编译的 .elf 固件",
    ),
    (
        "apply_embedded_path_vars",
        "写入本机工具路径变量 (embedded.*)，支持团队零硬编码共享",
        "效果：仓库 .vscode/ 只写 ${config:embedded.*} 占位符，每人盘符存在自己电脑全局配置里，队友拉代码直接用",
    ),
]


def inspect_settings_status(
    settings_path: Path | str,
    paths: ToolchainPathHints,
) -> dict[str, tuple[str, str]]:
    """只读对比当前 settings.json，返回每项体感配置的状态：(status, 中文标签)。"""
    try:
        existing = read_jsonc_file(settings_path, default={})
    except Exception:
        existing = {}
    if not isinstance(existing, dict):
        existing = {}

    status_map: dict[str, tuple[str, str]] = {}
    all_false = SettingsOptions(
        apply_clangd=False,
        apply_cmake_ninja=False,
        apply_cortex_debug=False,
        apply_material_icon_fix=False,
        apply_disable_auto_guess_encoding=False,
        apply_smooth_ui=False,
        apply_bracket_color=False,
        apply_sticky_scroll=False,
        apply_inlay_hints_on_hold=False,
        apply_hide_cmake_launch_buttons=False,
        apply_embedded_path_vars=False,
    )
    for field_name, _, _ in SETTINGS_OPTION_META:
        single_opt = SettingsOptions(**{**asdict(all_false), field_name: True})
        patch = build_settings_patch(single_opt, paths, existing_settings=existing)
        if not patch:
            status_map[field_name] = ("unset", "待填写路径")
            continue
        matched = 0
        present = 0
        for k, v in patch.items():
            if k in existing:
                present += 1
                if existing[k] == v:
                    matched += 1
        if matched == len(patch):
            status_map[field_name] = ("applied", "已生效")
        elif present > 0:
            status_map[field_name] = ("partial", "待更新")
        else:
            status_map[field_name] = ("unset", "未配置")
    return status_map


def inspect_keybindings_status(keybindings_path: Path | str) -> dict[str, str]:
    """只读检测 keybindings.json 中 F7 / F8 的当前绑定状态。"""
    try:
        existing = read_jsonc_file(keybindings_path, default=[])
    except Exception:
        existing = []
    if not isinstance(existing, list):
        existing = []

    result: dict[str, str] = {}
    for key, expected_cmd in (("f7", "workbench.action.tasks.build"), ("f8", "workbench.action.tasks.runTask")):
        found = [
            item
            for item in existing
            if isinstance(item, dict) and str(item.get("key", "")).strip().lower() == key
        ]
        if not found:
            result[key] = f"{key.upper()}：未绑定"
        elif any(item.get("command") == expected_cmd for item in found):
            item = next(x for x in found if x.get("command") == expected_cmd)
            extra = f" -> {item['args']}" if item.get("args") else ""
            result[key] = f"{key.upper()}：已生效 ({expected_cmd}{extra})"
        else:
            cmds = ", ".join(str(x.get("command", "")) for x in found)
            result[key] = f"{key.upper()}：已有其他绑定 ({cmds})，应用时将跳过保护"
    return result


def preview_settings_changes(
    settings_path: Path | str,
    options: SettingsOptions,
    paths: ToolchainPathHints,
) -> list[str]:
    """生成应用前 settings.json 变更预览列表，让用户明确知道将改什么、保留什么。"""
    try:
        existing = read_jsonc_file(settings_path, default={})
    except Exception as exc:
        return [f"[提示] 当前 settings.json 读取异常：{exc}"]
    if not isinstance(existing, dict):
        return ["[提示] 当前 settings.json 根节点非 JSON 对象"]

    patch = build_settings_patch(options, paths, existing_settings=existing)
    unrelated_count = sum(1 for k in existing if k not in patch)
    has_claude = any(k.startswith("claudeCode") for k in existing)

    lines: list[str] = []
    if not patch:
        lines.append("当前未勾选任何配置项，点击应用不会改动任何字段。")
    else:
        for k, v in patch.items():
            val_str = json.dumps(v, ensure_ascii=False)
            if len(val_str) > 90:
                val_str = val_str[:87] + "..."
            if k not in existing:
                lines.append(f"[新增] {k} = {val_str}")
            elif existing[k] != v:
                lines.append(f"[更新] {k} -> {val_str}")
            else:
                lines.append(f"[不变] {k}（已是推荐值）")

    preserve_note = f"[安全保留] 其余 {unrelated_count} 个原有配置字段保持不动"
    if has_claude:
        preserve_note += "（含 claudeCode.* 密钥配置）"
    lines.append(preserve_note)
    if patch:
        try:
            merge = preview_object_merge(settings_path, patch)
            if merge.had_comments and not merge.preserved_format:
                lines.append("[注意] 该文件结构特殊无法原位修改，应用时将整文件重写，注释会丢失（原文件会先完整备份）")
            elif merge.had_comments:
                lines.append("[格式] 原文件中的注释与排版会原样保留")
        except (OSError, ValueError):
            pass
    return lines


def apply_vscode_settings(
    settings_path: Path | str,
    options: SettingsOptions,
    paths: ToolchainPathHints,
    backup_mgr: BackupManager,
) -> tuple[str, list[str], bool]:
    """安全备份并增量写入 VS Code 全局 settings.json（原位修改，保留注释与排版）。

    返回 (snapshot_id, updated_keys, comments_preserved)。comments_preserved=False 表示原文件
    含注释但结构特殊、只能整文件重写（原文件已完整备份）。
    """
    target = Path(settings_path)
    existing = read_jsonc_file(target, default={})
    if not isinstance(existing, dict):
        raise ValueError(f"settings.json 根节点不是 JSON 对象：{target}")

    patch = build_settings_patch(options, paths, existing_settings=existing)
    snap = backup_mgr.backup_file(target, tag="vscode_settings", description="修改 VS Code settings.json 前自动快照")
    result = merge_jsonc_object_file(target, patch)
    return snap.snapshot_id, list(patch.keys()), result.preserved_format or not result.had_comments


def apply_keil_keybindings(
    keybindings_path: Path | str,
    probe_type: str,
    backup_mgr: BackupManager,
    task_prefix: str = "",
) -> tuple[str, list[str], list[str], bool]:
    """绑定 Keil 肌肉记忆快捷键 F7（编译）与 F8（编译并烧录），不覆盖已有冲突绑定。

    task_prefix：Monorepo 中工程任务名带前缀（如 "board_f4: "）时传入，F8 才能找到对应的烧录任务。
    返回 (snapshot_id, applied_messages, conflict_messages, comments_preserved)。
    """
    target = Path(keybindings_path)
    existing = read_jsonc_file(target, default=[])
    if not isinstance(existing, list):
        raise ValueError(f"keybindings.json 根节点不是 JSON 数组：{target}")

    prefix = task_prefix.strip()
    if prefix and not prefix.endswith(" "):
        prefix += " "
    flash_task_label = prefix + (
        "Flash (OpenOCD ST-Link)" if probe_type.lower().startswith("stlink") else "Flash (OpenOCD DAP-Link)"
    )
    own_flash_labels = {
        p + lbl
        for p in {"", prefix}
        for lbl in ("Flash (OpenOCD ST-Link)", "Flash (OpenOCD DAP-Link)")
    }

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
    original_len = len(updated)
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

        # 只有「工具箱自己写过的绑定」才允许更新：命令相同，且（F7 无 args / F8 的 args 是工具箱的烧录任务名）。
        # 用户自己的 runTask 绑定（args 指向别的任务）一律视为冲突并保留。
        same_cmd_idx = None
        for idx in matching_indices:
            item = updated[idx]
            if item.get("command") != rule["command"]:
                continue
            if "args" in rule:
                if item.get("args") in own_flash_labels:
                    same_cmd_idx = idx
                    break
            elif not item.get("args"):
                same_cmd_idx = idx
                break

        if same_cmd_idx is not None:
            new_rule = dict(rule)
            if updated[same_cmd_idx].get("when"):
                new_rule["when"] = updated[same_cmd_idx]["when"]
            updated[same_cmd_idx] = new_rule
            desc = f"{rule['key'].upper()} -> {rule['command']}" + (
                f" ({rule['args']})" if "args" in rule else ""
            )
            applied.append(f"更新同类绑定：{desc}")
        else:
            existing_cmds = [
                str(updated[i].get("command", "")) + (f"({updated[i]['args']})" if updated[i].get("args") else "")
                for i in matching_indices
            ]
            conflicts.append(
                f"跳过 {rule['key'].upper()}：已存在你自己的绑定 {', '.join(existing_cmds)}（按安全规则保留原绑定）"
            )

    replacements = {i: updated[i] for i in range(original_len) if updated[i] != existing[i]}
    appends = updated[original_len:]
    result = merge_jsonc_array_file(target, replacements, appends)
    return snap.snapshot_id, applied, conflicts, result.preserved_format or not result.had_comments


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
        tools_root=str(raw.get("tools_root") or default_tools_root()),
        proxy_enabled=bool(raw.get("proxy_enabled", False)),
        proxy_url=str(raw.get("proxy_url") or ""),
        probe_type=str(raw.get("probe_type") or "cmsis-dap"),
        bind_keil_keys=bool(raw.get("bind_keil_keys", True)),
        extensions=[str(x) for x in exts if str(x).strip()],
        settings_options=default_opts,
    )
