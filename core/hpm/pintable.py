"""工具箱内置的引脚表：读出芯片每个外设信号可选的引脚和板卡当前的分配，改完后生成 pinmux.c / pinmux.h。

数据来源（全部来自所选 hpm_sdk，不依赖官方引脚工具）：
- 可选引脚：soc/<系列>/<芯片>/hpm_iomux.h 中的 ``IOC_<引脚>_FUNC_CTL_<外设><编号>_<信号>``；
- 外设实例是否存在：hpm_soc*.h 中的 ``HPM_<外设><编号>``；
- 当前分配：板卡目录 pinmux.c 中实际生效（未注释）的 FUNC_CTL 赋值；
- 已被 GPIO / LED / 按键等其它函数占用的引脚：同一个 pinmux.c 里非外设函数用到的引脚，用于冲突提示。

不知道封装：SDK 头文件里没有「某个引脚在哪种封装上引出」的信息，所以选了封装上不存在的引脚不会报错。
只管复用功能：上下拉、驱动强度等 PAD_CTL 沿用原引脚的设置，时钟不涉及。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.hpm.board import HpmBoard, soc_dir
from core.hpm.pinmux import PERIPH_FUNCS, HpmpcFile, PinmuxResult, PinSel, generate_pinmux, load_soc_macros, parse_existing_pinmux
from core.textio import write_text_atomic

_GROUPS = tuple(PERIPH_FUNCS)  # CAN / MCAN / UART / SPI / I2C / PWM / USB / GPTMR
_SIG_RE = re.compile(r"^(" + "|".join(sorted(_GROUPS, key=len, reverse=True)) + r")(\d+)_(\w+)$")
_IOMUX_RE = re.compile(r"#define\s+IOC_(P[A-Z]\d\d)_FUNC_CTL_(\w+)\s")
_PAD_REF_RE = re.compile(r"PAD\[\s*(\w+)\s*\]")
# 表格里信号的显示顺序（其余按字母）
_SIG_ORDER = ["TXD", "RXD", "SCLK", "MOSI", "MISO", "CSN", "CS_0", "CS_1", "CS_2", "CS_3", "SCL", "SDA", "ID", "OC", "PWR", "RTS", "CTS", "DE", "STBY"]
GROUP_TITLES = {"CAN": "CAN", "MCAN": "CAN (MCAN)", "UART": "串口", "SPI": "SPI", "I2C": "I2C", "PWM": "PWM", "USB": "USB", "GPTMR": "定时器"}


def split_signal(macro_suffix: str) -> Optional[tuple[str, str, str]]:
    """'CAN0_TXD' → ('CAN', 'CAN0', 'TXD')；'PWM0_P_0' → ('PWM', 'PWM0', 'P_0')。"""
    m = _SIG_RE.match(macro_suffix)
    if not m:
        return None
    return m.group(1), m.group(1) + m.group(2), m.group(3)


def _sig_sort_key(sig: str) -> tuple:
    return (_SIG_ORDER.index(sig) if sig in _SIG_ORDER else len(_SIG_ORDER), sig)


def _inst_sort_key(inst: str) -> tuple:
    m = re.match(r"([A-Z]+)(\d+)", inst)
    return (_GROUPS.index(m.group(1)) if m and m.group(1) in _GROUPS else 99, int(m.group(2)) if m else 0, inst)


def soc_signal_options(sdk_base: Path | str, soc: str) -> dict[str, dict[str, list[str]]]:
    """{外设实例: {信号: [可选引脚...]}}，只含工具箱会生成的外设，且 SDK 里确实有这个实例。"""
    d = soc_dir(sdk_base, soc)
    if d is None:
        raise FileNotFoundError(f"在 {sdk_base}\\soc 中找不到 {soc}")
    macros = load_soc_macros(sdk_base, soc)
    out: dict[str, dict[str, list[str]]] = {}
    for h in sorted(d.glob("hpm_iomux.h")):
        for pad, suffix in _IOMUX_RE.findall(h.read_text(encoding="utf-8", errors="ignore")):
            sp = split_signal(suffix)
            if sp is None or f"HPM_{sp[1]}" not in macros.instances:
                continue
            pads = out.setdefault(sp[1], {}).setdefault(sp[2], [])
            if pad not in pads:
                pads.append(pad)
    return {i: {s: sorted(p) for s, p in sorted(sigs.items(), key=lambda kv: _sig_sort_key(kv[0]))} for i, sigs in sorted(out.items(), key=lambda kv: _inst_sort_key(kv[0]))}


@dataclass
class PinTable:
    soc: str
    board_dir: str
    options: dict[str, dict[str, list[str]]]  # 实例 → 信号 → 可选引脚
    assigned: dict[tuple[str, str], str]  # (实例, 信号) → 引脚（板卡当前分配）
    commented: set[tuple[str, str]]  # 原 pinmux.c 中被注释掉的分配（生成时保持注释）
    other_use: dict[str, str]  # 引脚 → 占用它的非外设函数（GPIO / LED / 按键 ...）
    aliases: dict[str, list[str]]  # 引脚 → pinmux.h 里的别名
    old_funcs: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)

    def instances_in_use(self) -> list[str]:
        used = {i for (i, _s) in self.assigned} | {i for (i, _s) in self.commented}
        return sorted(used, key=_inst_sort_key)

    def alias_for(self, inst: str, pad: str) -> str:
        labs = self.aliases.get(pad, [])
        return next((x for x in labs if x.upper().startswith(inst)), labs[0] if labs else "")


def load_pin_table(board_dir: Path | str, sdk_base: Path | str, soc: str) -> PinTable:
    d = Path(board_dir)
    options = soc_signal_options(sdk_base, soc)
    old = parse_existing_pinmux(d)
    t = PinTable(soc.upper(), str(d), options, {}, set(), {}, {})
    for lab, pad in old.labels.items():
        t.aliases.setdefault(pad, []).append(lab)
    t.old_funcs = set(old.functions)
    for (pad, suffix) in old.active:
        sp = split_signal(suffix)
        if sp is None:
            continue
        key = (sp[1], sp[2])
        if key in t.assigned and t.assigned[key] != pad:
            t.notes.append(f"{sp[1]}.{sp[2]} 在原 pinmux.c 中配置了两个引脚（{t.assigned[key]}、{pad}），表格显示第一个")
            continue
        t.assigned[key] = pad
    for (pad, suffix) in old.commented:
        sp = split_signal(suffix)
        if sp is not None and (sp[1], sp[2]) not in t.assigned:
            t.commented.add((sp[1], sp[2]))
            t.assigned[(sp[1], sp[2])] = pad
    periph_funcs = {f for f, _t in PERIPH_FUNCS.values()}
    for name, body in old.functions.items():
        if name in periph_funcs:
            continue
        for ref in _PAD_REF_RE.findall(re.sub(r"//[^\n]*", "", body)):
            m = re.match(r"IOC_PAD_(P[A-Z]\d\d)$", ref)
            pad = m.group(1) if m else old.labels.get(ref, "")
            if pad:
                t.other_use.setdefault(pad, name)
    missing = sorted({i for (i, _s) in t.assigned if i not in options})
    if missing:
        t.notes.append("这些外设在所选 SDK 中找不到，表格不显示：" + ", ".join(missing))
        t.assigned = {k: v for k, v in t.assigned.items() if k[0] in options}
    return t


# ----------------------------------------------------------------------
# 冲突
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class PinIssue:
    level: str  # "error"：生成会出错；"warn"：能生成但要注意
    inst: str
    signal: str
    text: str


def check_selection(table: PinTable, selection: dict[tuple[str, str], str]) -> list[PinIssue]:
    issues: list[PinIssue] = []
    by_pad: dict[str, list[tuple[str, str]]] = {}
    for key, pad in selection.items():
        if pad:
            by_pad.setdefault(pad, []).append(key)
    for pad, keys in by_pad.items():
        if len(keys) > 1:
            who = "、".join(f"{i}.{s}" for i, s in keys)
            # 原板卡文件里就共用的引脚（SDK 评估板常见：不同例程各用其中一个外设）不算新冲突，保持原样
            untouched = all(table.assigned.get(k) == pad for k in keys)
            for i, s in keys:
                if untouched:
                    issues.append(PinIssue("warn", i, s, f"原板卡文件中 {who} 共用 {pad}（不同例程各用一个），保持原样"))
                else:
                    issues.append(PinIssue("error", i, s, f"{pad} 同时分配给了 {who}"))
        elif pad in table.other_use:
            i, s = keys[0]
            if table.assigned.get((i, s)) != pad:
                issues.append(PinIssue("warn", i, s, f"{pad} 已被 {table.other_use[pad]}() 使用，两边会互相覆盖"))
    for (i, s), pad in selection.items():
        if pad and pad not in table.options.get(i, {}).get(s, []):
            issues.append(PinIssue("error", i, s, f"{pad} 不能作为 {i}.{s}"))
    return issues


# ----------------------------------------------------------------------
# 生成
# ----------------------------------------------------------------------
def selection_to_hpmpc(table: PinTable, selection: dict[tuple[str, str], str]) -> HpmpcFile:
    pins: list[PinSel] = []
    labels: dict[str, str] = {}
    for (inst, sig), pad in selection.items():
        if not pad:
            continue
        group = split_signal(f"{inst}_{sig}")[0]
        old_pad = table.assigned.get((inst, sig), "")
        label = table.alias_for(inst, old_pad) if old_pad else ""
        if not label:
            label = table.alias_for(inst, pad)
        moved = old_pad if old_pad and old_pad != pad else ""
        pins.append(PinSel(pad, group, inst, f"{inst}_{sig}", f"{group}.{inst}.{sig}", label, {}, "", moved_from=moved))
        if label:
            labels[pad] = label
    return HpmpcFile(path="工具箱引脚表", soc=table.soc, package="", function="init_pins", pins=pins, labels=labels)


def clear_functions(table: PinTable, selection: dict[tuple[str, str], str]) -> set[str]:
    """原来有、现在一个引脚都不分配的外设函数：生成空函数（board.c 仍会调用它们）。"""
    used_funcs = {PERIPH_FUNCS[split_signal(f"{i}_{s}")[0]][0] for (i, s), p in selection.items() if p}
    return {fname for fname, _t in PERIPH_FUNCS.values() if fname in table.old_funcs and fname not in used_funcs}


def preview_pin_table(table: PinTable, selection: dict[tuple[str, str], str], sdk_base: Path | str, board_dir: Optional[Path | str] = None) -> PinmuxResult:
    errs = [x for x in check_selection(table, selection) if x.level == "error"]
    if errs:
        raise ValueError("引脚表有冲突：\n" + "\n".join(f"{x.inst}.{x.signal}：{x.text}" for x in errs))
    return generate_pinmux(
        selection_to_hpmpc(table, selection), board_dir or table.board_dir, sdk_base, table.soc, clear_funcs=clear_functions(table, selection)
    )


def apply_pin_table(
    table: PinTable,
    selection: dict[tuple[str, str], str],
    sdk_base: Path | str,
    board_dir: Optional[Path | str] = None,
    backup_mgr: Optional[BackupManager] = None,
) -> PinmuxResult:
    """把引脚表写进 board_dir（默认是读取它的板卡目录）的 pinmux.c / pinmux.h（必要时同步 board.c）。"""
    d = Path(board_dir or table.board_dir)
    res = preview_pin_table(table, selection, sdk_base, d)
    files = {"pinmux.c": res.pinmux_c, "pinmux.h": res.pinmux_h}
    if res.board_c is not None:
        files["board.c"] = res.board_c
    for name, content in files.items():
        p = d / name
        if backup_mgr is not None and p.is_file():
            backup_mgr.backup_file(p, tag="hpm_pinmux", description=f"套用引脚表前备份 {d.name}/{name}")
        write_text_atomic(p, content, newline="\n")
    return res


def selection_differs(table: PinTable, selection: dict[tuple[str, str], str]) -> bool:
    cur = {k: v for k, v in table.assigned.items() if v}
    new = {k: v for k, v in selection.items() if v}
    return cur != new


def save_as_new_board(board: HpmBoard, new_name: str, table: PinTable, selection: dict[tuple[str, str], str], sdk_base: Path | str, library: Path) -> Path:
    """把当前板卡方案复制一份并套用引脚表，作为新的板卡方案（同一块板子的另一套引脚）。"""
    from core.hpm.board_lib import validate_board_name

    name = validate_board_name(new_name)
    dest = library / name
    if dest.exists():
        raise FileExistsError(f"板卡方案 {name} 已存在")
    src = Path(board.board_dir)
    tmp = dest.with_name(dest.name + ".creating")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp)
    try:
        for ext in (".yaml", ".cfg", ".hpmpc"):
            old = tmp / f"{src.name}{ext}"
            if old.is_file():
                old.rename(tmp / f"{name}{ext}")
        (tmp / ".toolbox_board.json").unlink(missing_ok=True)
        apply_pin_table(table, selection, sdk_base, board_dir=tmp)
        shutil.move(str(tmp), str(dest))
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return dest


__all__ = [
    "GROUP_TITLES",
    "PinIssue",
    "PinTable",
    "apply_pin_table",
    "check_selection",
    "clear_functions",
    "load_pin_table",
    "preview_pin_table",
    "save_as_new_board",
    "selection_differs",
    "selection_to_hpmpc",
    "soc_signal_options",
    "split_signal",
]
