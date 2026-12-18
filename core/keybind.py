"""统一快捷键：编译 / 编译并烧录 / 编译+烧录+调试，STM32 与 HPM 工程通用，按键可改并检查冲突。

做法：
- 每个工程的 tasks.json 都有一个同名任务「编译并烧录」（STM32 指向所选下载器的 OpenOCD 烧录，HPM 指向 HPM OpenOCD 烧录），
  所以「编译并烧录」键只需要一条 ``workbench.action.tasks.runTask`` 绑定就能在所有工程里用；
  多板总仓里任务名带板卡前缀，按键后 VS Code 弹出按名字过滤的列表，选择烧哪块板；
- 「编译」键绑定 ``workbench.action.tasks.build``（运行默认编译任务，与 Ctrl+Shift+B 相同）；
- 「编译+烧录+调试」键绑定 ``workbench.action.debug.start``（与 F5 相同）：调试配置的 preLaunchTask 先编译，
  Cortex-Debug / CDT GDB 在连接后下载程序（HPM 调试配置里写了 imageAndSymbols.imageFileName）。

冲突规则：
- 你自己在 keybindings.json 里写的绑定、以及系统级常用键（复制粘贴保存等）→ 不允许，必须换键；
- VS Code 自带默认功能或插件提供的绑定 → 列出会被覆盖的功能，确认后才写入；
- 工具箱自己以前写的绑定（含旧版 F7 / F8 → Flash (OpenOCD ...)）在改键时自动移除。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.jsonc import merge_jsonc_array_file, read_jsonc_file

FLASH_TASK_LABEL = "编译并烧录"


@dataclass(frozen=True)
class KeyAction:
    key: str  # build / flash / debug
    title: str
    command: str
    args: Optional[str]
    when: Optional[str]
    default_key: str
    builtin_key: str = ""  # VS Code 自带的同功能按键（选它就不需要写绑定）


ACTIONS: dict[str, KeyAction] = {
    "build": KeyAction("build", "编译", "workbench.action.tasks.build", None, None, "f7", "ctrl+shift+b"),
    "flash": KeyAction("flash", "编译并烧录", "workbench.action.tasks.runTask", FLASH_TASK_LABEL, None, "f8"),
    "debug": KeyAction("debug", "编译 + 烧录 + 调试", "workbench.action.debug.start", None, "!inDebugMode", "f5", "f5"),
}
DEFAULT_KEYS = {k: a.default_key for k, a in ACTIONS.items()}

# 旧版工具箱写过的绑定（改键时一并清理）
_LEGACY_FLASH_ARGS = re.compile(r"^(?:.+: )?Flash \(OpenOCD (?:ST-Link|DAP-Link)\)$")

# Windows 上 VS Code 自带的常见默认快捷键（只列出容易被选中的）
_VSCODE_DEFAULTS: dict[str, str] = {
    "f1": "显示命令面板",
    "f2": "重命名符号",
    "f3": "查找下一个",
    "f4": "下一个搜索结果 / 引用",
    "f5": "开始调试 / 继续",
    "f6": "焦点切到下一个区域",
    "f7": "差异编辑器：下一处差异",
    "f8": "转到下一个问题（错误 / 警告）",
    "f9": "切换断点",
    "f10": "调试：单步跳过",
    "f11": "调试：单步进入 / 全屏",
    "f12": "转到定义",
    "shift+f5": "停止调试",
    "ctrl+f5": "以非调试模式运行",
    "ctrl+shift+f5": "重启调试",
    "shift+f11": "调试：单步跳出",
    "shift+f12": "查找所有引用",
    "ctrl+f12": "转到实现",
    "alt+f12": "速览定义",
    "ctrl+shift+b": "运行默认编译任务",
    "ctrl+b": "显示 / 隐藏侧边栏",
    "ctrl+g": "转到行",
    "ctrl+d": "选择下一个相同内容",
    "ctrl+w": "关闭编辑器",
    "ctrl+n": "新建文件",
    "ctrl+o": "打开文件",
    "ctrl+h": "替换",
    "ctrl+/": "切换行注释",
    "ctrl+`": "切换终端",
    "ctrl+tab": "切换已打开的编辑器",
    "ctrl+shift+f": "在文件中搜索",
    "ctrl+shift+e": "资源管理器",
}
# 不允许占用的键：系统级常用操作或 VS Code 组合键前缀
_FORBIDDEN: dict[str, str] = {
    "ctrl+c": "复制",
    "ctrl+v": "粘贴",
    "ctrl+x": "剪切",
    "ctrl+z": "撤销",
    "ctrl+y": "重做",
    "ctrl+s": "保存",
    "ctrl+a": "全选",
    "ctrl+f": "查找",
    "ctrl+p": "快速打开文件",
    "ctrl+shift+p": "命令面板",
    "ctrl+k": "VS Code 组合键前缀（Ctrl+K 后再按一个键）",
    "alt+f4": "关闭窗口",
    "escape": "取消",
    "enter": "回车",
    "tab": "Tab",
    "backspace": "退格",
    "delete": "删除",
}
_MOD_ORDER = ("ctrl", "shift", "alt", "win")
_MOD_ALIASES = {"control": "ctrl", "cmd": "win", "meta": "win", "super": "win", "option": "alt"}


# ----------------------------------------------------------------------
# 按键格式
# ----------------------------------------------------------------------
def normalize_key(key: str) -> str:
    """统一成 VS Code 写法并固定修饰键顺序：'Shift+Ctrl+F5' → 'ctrl+shift+f5'。"""
    k = (key or "").strip().lower()
    if not k or " " in k:  # 组合键序列（ctrl+k ctrl+s）不支持
        return k
    parts = [p for p in k.split("+") if p] if k != "+" else ["+"]
    if k.endswith("++"):
        parts = [p for p in k[:-2].split("+") if p] + ["+"]
    mods = sorted({_MOD_ALIASES.get(p, p) for p in parts[:-1]}, key=lambda m: _MOD_ORDER.index(m) if m in _MOD_ORDER else 9)
    return "+".join([*mods, parts[-1]]) if parts else ""


_QT_NAMES = {
    "pgup": "pageup", "pgdown": "pagedown", "ins": "insert", "del": "delete", "return": "enter", "esc": "escape",
    "meta": "win", "backtab": "tab", "print": "printscreen",
}


def qt_to_vscode(seq: str) -> str:
    """Qt QKeySequence.toString() → VS Code 按键：'Ctrl+Shift+B' → 'ctrl+shift+b'。"""
    s = (seq or "").split(",")[0].strip()
    if not s:
        return ""
    if s.endswith("++"):
        parts = s[:-2].split("+") + ["+"]
    else:
        parts = s.split("+")
    out = [_QT_NAMES.get(p.strip().lower(), p.strip().lower()) for p in parts if p.strip()]
    return normalize_key("+".join(out))


_VS_TO_QT = {"pageup": "PgUp", "pagedown": "PgDown", "insert": "Ins", "delete": "Del", "enter": "Return", "escape": "Esc", "win": "Meta"}


def vscode_to_qt(key: str) -> str:
    """VS Code 按键 → Qt QKeySequence 文本：'ctrl+pageup' → 'Ctrl+PgUp'。"""
    k = normalize_key(key)
    out = []
    for p in k.split("+") if k else []:
        if p in _VS_TO_QT:
            out.append(_VS_TO_QT[p])
        elif re.fullmatch(r"f\d+", p) or len(p) == 1:
            out.append(p.upper())
        else:
            out.append(p.capitalize())
    return "+".join(out)


def display_key(key: str) -> str:
    k = normalize_key(key)
    if not k:
        return "（未设置）"
    return "+".join(p.upper() if re.fullmatch(r"f\d+", p) else p.capitalize() if len(p) > 1 else p.upper() for p in k.split("+"))


def validate_key_format(key: str) -> str:
    k = normalize_key(key)
    if not k:
        raise ValueError("按键不能为空")
    if " " in k:
        raise ValueError("不支持组合键序列（例如 Ctrl+K Ctrl+S），请只按一个组合")
    base = k.split("+")[-1]
    mods = k.split("+")[:-1]
    if base in _MOD_ORDER:
        raise ValueError("不能只按修饰键（Ctrl / Shift / Alt）")
    if not mods and not re.fullmatch(r"f\d{1,2}", base):
        raise ValueError("单独的字母 / 数字键会影响打字，请加上 Ctrl / Alt，或使用 F1~F12")
    if mods == ["shift"] and not re.fullmatch(r"f\d{1,2}", base):
        raise ValueError("Shift + 字母 / 符号会影响打字，请换一个组合")
    return k


# ----------------------------------------------------------------------
# 读取现状
# ----------------------------------------------------------------------
def _is_own(item: dict, action: KeyAction) -> bool:
    if item.get("command") != action.command:
        return False
    if action.key == "flash":
        a = item.get("args")
        return a == FLASH_TASK_LABEL or (isinstance(a, str) and bool(_LEGACY_FLASH_ARGS.match(a)))
    if action.key == "build":
        return not item.get("args")
    if action.key == "debug":
        return not item.get("args") and (item.get("when") in (None, "", action.when))
    return False


def _own_action(item: dict) -> Optional[str]:
    for k, a in ACTIONS.items():
        if _is_own(item, a):
            return k
    return None


def _load(path: Path | str) -> list:
    p = Path(path)
    if not p.is_file():
        return []
    data = read_jsonc_file(p, default=[])
    if not isinstance(data, list):
        raise ValueError(f"keybindings.json 根节点不是 JSON 数组：{p}")
    return data


def current_keys(keybindings_path: Path | str) -> dict[str, str]:
    """keybindings.json 中工具箱三项功能当前对应的按键；没有绑定时返回 VS Code 自带的同功能键（编译 Ctrl+Shift+B、调试 F5）。"""
    try:
        items = _load(keybindings_path)
    except (OSError, ValueError):
        items = []
    out: dict[str, str] = {}
    for it in items:
        if isinstance(it, dict):
            k = _own_action(it)
            if k and k not in out and it.get("key"):
                out[k] = normalize_key(str(it["key"]))
    for k, a in ACTIONS.items():
        if k not in out and a.builtin_key:
            out[k] = a.builtin_key
    return out


# ----------------------------------------------------------------------
# 冲突检测
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class KeyConflict:
    level: str  # "block"：不能用；"override"：会覆盖，需要确认
    source: str  # 你的 keybindings.json / VS Code 默认 / 插件名
    what: str

    @property
    def text(self) -> str:
        return f"{'✘' if self.level == 'block' else '!'} {self.source}：{self.what}"


def extension_keybindings(extensions_dir: Path | str) -> list[tuple[str, str, str, str]]:
    """已安装插件声明的快捷键：(按键, 插件, 命令, when)。"""
    d = Path(extensions_dir) if extensions_dir else None
    out: list[tuple[str, str, str, str]] = []
    if d is None or not d.is_dir():
        return out
    for ext in sorted(d.iterdir()):
        pj = ext / "package.json"
        if not pj.is_file():
            continue
        try:
            pk = json.loads(pj.read_text(encoding="utf-8", errors="ignore"))
        except ValueError:
            continue
        kbs = (pk.get("contributes") or {}).get("keybindings") or []
        if isinstance(kbs, dict):
            kbs = [kbs]
        name = pk.get("displayName") or ext.name.rsplit("-", 1)[0]
        if isinstance(name, str) and name.startswith("%"):
            name = ext.name.rsplit("-", 1)[0]
        for kb in kbs:
            if not isinstance(kb, dict):
                continue
            key = kb.get("win") or kb.get("key") or ""
            if key:
                out.append((normalize_key(str(key)), str(name), str(kb.get("command", "")), str(kb.get("when") or "")))
    return out


def find_conflicts(
    key: str,
    action: str,
    keybindings_path: Path | str = "",
    extensions_dir: Path | str = "",
    other_keys: Optional[dict[str, str]] = None,
    _ext_cache: Optional[list] = None,
) -> list[KeyConflict]:
    """检查把 action 绑定到 key 时会和什么冲突。"""
    k = validate_key_format(key)
    a = ACTIONS[action]
    out: list[KeyConflict] = []
    for other, ok in (other_keys or {}).items():
        if other != action and normalize_key(ok) == k:
            out.append(KeyConflict("block", "工具箱", f"已用于「{ACTIONS[other].title}」"))
    if k in _FORBIDDEN:
        out.append(KeyConflict("block", "系统常用键", _FORBIDDEN[k]))
    if keybindings_path:
        try:
            items = _load(keybindings_path)
        except (OSError, ValueError):
            items = []
        for it in items:
            if not isinstance(it, dict) or normalize_key(str(it.get("key", ""))) != k:
                continue
            cmd = str(it.get("command", ""))
            if cmd.startswith("-") or _own_action(it):
                continue  # 移除默认绑定的条目、工具箱自己的绑定不算冲突
            args = f"（{it['args']}）" if it.get("args") else ""
            out.append(KeyConflict("block", "你的 keybindings.json", f"{cmd}{args}"))
    if k == a.builtin_key:
        return out  # VS Code 自带就是这个功能
    if k in _VSCODE_DEFAULTS:
        out.append(KeyConflict("override", "VS Code 默认", _VSCODE_DEFAULTS[k]))
    for ek, name, cmd, when in (_ext_cache if _ext_cache is not None else extension_keybindings(extensions_dir)):
        if ek == k and cmd != a.command:
            scope = f"，仅在 {when}" if when else ""
            out.append(KeyConflict("override", f"插件 {name}", f"{cmd}{scope}"))
    return out


# ----------------------------------------------------------------------
# 写入
# ----------------------------------------------------------------------
def _binding(action: KeyAction, key: str) -> dict:
    d: dict = {"key": key, "command": action.command}
    if action.args:
        d["args"] = action.args
    if action.when:
        d["when"] = action.when
    return d


def apply_keys(
    keybindings_path: Path | str,
    keys: dict[str, str],
    backup_mgr: BackupManager,
    extensions_dir: Path | str = "",
) -> tuple[str, list[str], bool]:
    """按 keys（build / flash / debug → 按键）改写 keybindings.json。

    工具箱以前写的同类绑定先移除再写新的；选的就是 VS Code 自带同功能键（Ctrl+Shift+B / F5）时不写绑定。
    有 block 级冲突时抛 ValueError，不写盘。返回 (快照 id, 变更说明, 注释是否保留)。
    """
    norm = {a: validate_key_format(k) for a, k in keys.items() if a in ACTIONS}
    ext = extension_keybindings(extensions_dir)
    blocks = []
    for a, k in norm.items():
        blocks += [f"{ACTIONS[a].title}（{display_key(k)}）{c.text}" for c in find_conflicts(k, a, keybindings_path, "", norm, ext) if c.level == "block"]
    if blocks:
        raise ValueError("以下按键不能使用：\n" + "\n".join(blocks))
    target = Path(keybindings_path)
    existing = _load(target)
    removals: set[int] = set()
    messages: list[str] = []
    for idx, it in enumerate(existing):
        if isinstance(it, dict):
            own = _own_action(it)
            if own in norm:
                removals.add(idx)
                if normalize_key(str(it.get("key", ""))) != norm[own]:
                    messages.append(f"移除旧绑定：{display_key(str(it.get('key', '')))} → {ACTIONS[own].title}")
    appends = []
    for a, k in norm.items():
        act = ACTIONS[a]
        if k == act.builtin_key:
            messages.append(f"{act.title}：{display_key(k)}（VS Code 自带，无需绑定）")
            continue
        appends.append(_binding(act, k))
        messages.append(f"{act.title}：{display_key(k)}")
    snap = backup_mgr.backup_file(target, tag="vscode_keybindings", description="修改工具箱快捷键前自动快照")
    result = merge_jsonc_array_file(target, {}, appends, sorted(removals))
    return snap.snapshot_id, messages, result.preserved_format or not result.had_comments


def status_lines(keybindings_path: Path | str) -> list[str]:
    cur = current_keys(keybindings_path)
    return [f"{ACTIONS[a].title}：{display_key(cur[a]) if a in cur else '未绑定'}" for a in ACTIONS]


def compound_flash_task(flash_task_label: str, prefix: str = "") -> dict:
    """每个工程都生成的同名「编译并烧录」任务，指向该工程实际的烧录任务（烧录任务自己依赖编译）。"""
    return {
        "label": f"{prefix}{FLASH_TASK_LABEL}",
        "dependsOn": flash_task_label,
        "problemMatcher": [],
        "detail": f"[stm32-toolbox] 快捷键「编译并烧录」→ {flash_task_label}",
    }


__all__ = [
    "ACTIONS",
    "DEFAULT_KEYS",
    "FLASH_TASK_LABEL",
    "KeyAction",
    "KeyConflict",
    "apply_keys",
    "compound_flash_task",
    "current_keys",
    "display_key",
    "extension_keybindings",
    "find_conflicts",
    "normalize_key",
    "qt_to_vscode",
    "vscode_to_qt",
    "status_lines",
    "validate_key_format",
]

