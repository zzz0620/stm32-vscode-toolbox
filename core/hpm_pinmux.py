"""先楫官方引脚工具（HPM Pinmux Tool）工程文件 .hpmpc → hpm_sdk 板级 pinmux.c / pinmux.h。

官方工具只生成一个整体的 init_pins()，而 hpm_sdk 的 board.c 调用的是按外设拆分的
init_uart_pins(UART_Type *) / init_can_pins(...) 等函数。这里按 SDK 约定生成这些函数，并且：

- 只生成常用外设（CAN/MCAN/UART/SPI/I2C/PWM/USB/GPTMR），其余外设与 GPIO 函数原样保留原 pinmux.c 里的实现；
- 原 pinmux.c 中同一引脚同一功能的手改内容会被保留：FUNC_CTL 上追加的 LOOP_BACK 等标志、PAD_CTL 设置、
  以及被注释掉的复用（例如 SPI 片选改用 GPIO 时注释掉的 CSN）；
- 所有宏在生成前都对照 SDK 的 hpm_*iomux.h / hpm_soc.h 校验，不存在就报错，不会生成编不过的代码；
- 生成的函数不带 ``else { while (1); }``，引脚文件里没配的实例不会让 board_init 卡死。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.hpm_board import soc_dir

# 外设分组 → (函数名, 参数类型)；类型优先取原 pinmux.h 里的函数原型
PERIPH_FUNCS: dict[str, tuple[str, str]] = {
    "CAN": ("init_can_pins", "CAN_Type"),
    "MCAN": ("init_can_pins", "MCAN_Type"),
    "UART": ("init_uart_pins", "UART_Type"),
    "SPI": ("init_spi_pins", "SPI_Type"),
    "I2C": ("init_i2c_pins", "I2C_Type"),
    "PWM": ("init_pwm_pins", "PWM_Type"),
    "USB": ("init_usb_pins", "USB_Type"),
    "GPTMR": ("init_gptmr_pins", "GPTMR_Type"),
}
_FUNC_ORDER = ["init_can_pins", "init_uart_pins", "init_spi_pins", "init_i2c_pins", "init_pwm_pins", "init_usb_pins", "init_gptmr_pins"]
_PAD_RE = re.compile(r"^P[A-Z]\d\d$")


# ----------------------------------------------------------------------
# .hpmpc
# ----------------------------------------------------------------------
@dataclass
class PinSel:
    pad: str  # 例如 PB15
    group: str  # CAN / UART / GPIO ...
    instance: str  # CAN0 / UART1 / GPIO
    signal: str  # 宏后缀，例如 CAN0_TXD、PWM0_P_0、GPIO_A_00
    raw_signal: str
    label: str = ""
    pad_ctls: dict = field(default_factory=dict)
    next_ioc: str = ""  # BIOC / PIOC 第二级复用信号的宏后缀，例如 SOC_PZ_04
    moved_from: str = ""  # 引脚表把信号从原引脚改到新引脚时的原引脚：沿用原引脚的 LOOP_BACK / PAD_CTL 设置


@dataclass
class HpmpcFile:
    path: str
    soc: str
    package: str
    function: str
    pins: list[PinSel]
    labels: dict[str, str]
    other_functions: list[str] = field(default_factory=list)


def _sig_suffix(parts: list[str]) -> str:
    """["CAN0", "TXD"] → CAN0_TXD；["PWM0", "P[0]"] → PWM0_P_0；["GPIO", "A[00]"] → GPIO_A_00。"""
    s = "_".join(parts)
    return re.sub(r"\[(\w+)\]", r"_\1", s).upper()


def _split_signal(raw: str) -> tuple[str, str, str] | None:
    """把两种格式的 signal 统一成 (外设分组, 实例, 宏后缀)。

    旧格式（团队文件、插件 0.3 以前）："CAN.CAN0.TXD" / "PWM.PWM0.P[0]" / "GPIO.GPIO.A[00]"
    新格式（SDK 1.12+ 自带 tool_config.hpmpc）："CAN0.B.TXD" / "PWM0.C.P[2]" / "GPIO.A.E[30]"（中间一段是复用分组）
    """
    parts = raw.split(".")
    if len(parts) < 3:
        return None
    a, b = parts[0].upper(), parts[1].upper()
    rest = parts[2:]
    if a == "GPIO" and b == "GPIO":  # 旧 GPIO
        return "GPIO", "GPIO", _sig_suffix(["GPIO", *rest])
    if b.startswith(a) and b[len(a):].isdigit():  # 旧格式 分组.实例.信号（I2C.I2C0.SDA）
        return a, b, _sig_suffix([b, *rest])
    if a == "GPIO":  # 新 GPIO：GPIO.<组>.E[30]
        return "GPIO", "GPIO", _sig_suffix(["GPIO", *rest])
    m = re.fullmatch(r"(.*?)(\d+)", a)  # 新格式 实例.复用组.信号（I2C0.C.SDA → I2C）
    group = m.group(1) if m and m.group(1) else a
    return group, a, _sig_suffix([a, *rest])


def parse_hpmpc(path: Path | str) -> HpmpcFile:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取引脚文件 {p.name}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{p.name} 不是有效的 HPM Pinmux Tool 工程文件")
    if isinstance(data.get("content"), dict):  # 新格式
        content = data["content"]
        info = content.get("info") if isinstance(content.get("info"), dict) else {}
        funcs = (content.get("pinmux") or {}).get("functions")
        soc, package, labels_raw = info.get("socName"), info.get("packageName"), content.get("userLabels") or {}
        selected = ""
    else:
        funcs = data.get("functions")
        soc, package, labels_raw = data.get("socName"), data.get("packageName"), data.get("userLabels") or {}
        selected = str(data.get("selectFunctionName") or "")
    if not isinstance(funcs, dict) or not funcs:
        raise ValueError(f"{p.name} 不是有效的 HPM Pinmux Tool 工程文件（缺少 functions）")
    labels = {str(k).upper(): str(v) for k, v in labels_raw.items() if str(v).strip()} if isinstance(labels_raw, dict) else {}

    # 同一外设实例出现在多个函数里（如 init_spi1_pins 与 init_spi1_pins_with_gpio_as_cs）时，
    # 只取名字正好是 init_<实例>_pins 的那个，其次是第一个出现的
    names = [selected] if selected in funcs else []
    names += [n for n in funcs if n not in names]
    chosen: dict[str, tuple[str, list[PinSel]]] = {}
    for fname in names:
        fn = funcs[fname] if isinstance(funcs[fname], dict) else {}
        per_inst: dict[str, list[PinSel]] = {}
        for pad, sel in (fn.get("selectPins") or {}).items():
            pad = str(pad).upper()
            if not _PAD_RE.match(pad) or not isinstance(sel, dict):
                continue
            raw = str(sel.get("signal") or "")
            sp = _split_signal(raw)
            if sp is None:
                continue
            group, inst, sig = sp
            nxt = sel.get("nextIOC")
            nxt_sig = ""
            if isinstance(nxt, dict) and nxt.get("signal"):
                np = str(nxt["signal"]).split(".")
                nxt_sig = _sig_suffix(np[1:]) if len(np) >= 2 else ""
            per_inst.setdefault(inst, []).append(
                PinSel(pad, group, inst, sig, raw, labels.get(pad, ""),
                       sel.get("padCtls") if isinstance(sel.get("padCtls"), dict) else {}, nxt_sig)
            )
        for inst, pins in per_inst.items():
            exact = fname == f"init_{inst.lower()}_pins"
            if inst not in chosen or (exact and chosen[inst][0] != f"init_{inst.lower()}_pins"):
                chosen[inst] = (fname, pins)
    all_pins = [p_ for _f, ps in chosen.values() for p_ in ps]
    return HpmpcFile(
        path=str(p),
        soc=str(soc or "").strip().upper(),
        package=str(package or "").strip(),
        function=selected or "(按外设拆分)",
        pins=all_pins,
        labels=labels,
        other_functions=[],
    )


# ----------------------------------------------------------------------
# SDK 宏索引
# ----------------------------------------------------------------------
@dataclass
class SocMacros:
    func_ctl: set[str]  # IOC_PB15_FUNC_CTL_CAN0_TXD / BIOC_PZ04_FUNC_CTL_SOC_PZ_04 ...
    instances: set[str]  # HPM_CAN0 / HPM_UART1 ...
    has_bioc: bool
    has_pioc: bool


def load_soc_macros(sdk_base: Path | str, soc: str) -> SocMacros:
    d = soc_dir(sdk_base, soc)
    if d is None:
        raise FileNotFoundError(f"在 {sdk_base}\\soc 中找不到 {soc}，请确认 sdk_env 版本支持该芯片")
    func_ctl: set[str] = set()
    for h in d.glob("hpm_*iomux.h"):
        func_ctl.update(re.findall(r"#define\s+((?:IOC|BIOC|PIOC)_P[A-Z]\d\d_FUNC_CTL_\w+)", h.read_text(encoding="utf-8", errors="ignore")))
    # 外设实例宏：1.10 在 hpm_soc.h，1.13 起移到 hpm_soc_ip.h
    instances: set[str] = set()
    for h in d.glob("hpm_soc*.h"):
        instances.update(re.findall(r"#define\s+(HPM_[A-Z0-9_]+)\s+\(\(", h.read_text(encoding="utf-8", errors="ignore")))
    return SocMacros(func_ctl, instances, "HPM_BIOC" in instances, "HPM_PIOC" in instances)


# ----------------------------------------------------------------------
# 原 pinmux.c / pinmux.h
# ----------------------------------------------------------------------
@dataclass
class ExistingPinmux:
    labels: dict[str, str]  # 宏名 → pad（来自 pinmux.h 的 #define X IOC_PAD_Pxx）
    includes_h: list[str]
    includes_c: list[str]
    prototypes: dict[str, str]  # 函数名 → 参数列表文本
    functions: dict[str, str]  # 函数名 → 完整定义文本（原样）
    func_order: list[str]
    active: dict[tuple[str, str], str]  # (pad, signal) → FUNC_CTL 额外标志（如 " | IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1)"）
    commented: set[tuple[str, str]]
    pad_ctl: dict[str, list[str]]  # pad → PAD_CTL 赋值表达式（原样）
    other_macros: list[str] = field(default_factory=list)  # pinmux.h 里非引脚别名的 #define


_FUNC_DEF_RE = re.compile(r"^[ \t]*(?:static\s+)?(?:inline\s+)?void\s+(\w+)\s*\(([^)]*)\)\s*\{", re.M)
_FUNC_CTL_RE = re.compile(r"HPM_IOC->PAD\[\s*(\w+)\s*\]\.FUNC_CTL\s*=\s*IOC_(P[A-Z]\d\d)_FUNC_CTL_(\w+)\s*([^;]*);")
_PAD_CTL_RE = re.compile(r"HPM_IOC->PAD\[\s*(\w+)\s*\]\.PAD_CTL\s*=\s*([^;]+);")


def _blank(m: re.Match) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in m.group(0))


def _strip_comments(text: str) -> str:
    """把注释替换成等长空白（保留换行），这样在去注释文本里找到的位置可以直接用于原文。"""
    return re.sub(r"/\*.*?\*/|//[^\n]*", _blank, text, flags=re.S)


def _extract_functions(text: str) -> tuple[dict[str, str], list[str]]:
    """按大括号配对截取顶层 void 函数定义（原样文本，含其前面紧贴的注释）。"""
    out: dict[str, str] = {}
    order: list[str] = []
    clean = _strip_comments(text)  # 与原文等长换行，用于配对时忽略注释里的括号
    for m in _FUNC_DEF_RE.finditer(clean):
        start = m.start()
        depth, i = 0, m.end() - 1
        while i < len(clean):
            if clean[i] == "{":
                depth += 1
            elif clean[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth != 0:
            continue
        name = m.group(1)
        if name not in out:
            out[name] = text[start : i + 1].strip("\n")
            order.append(name)
    return out, order


def parse_existing_pinmux(board_dir: Path | str) -> ExistingPinmux:
    d = Path(board_dir)
    c_text = (d / "pinmux.c").read_text(encoding="utf-8", errors="ignore") if (d / "pinmux.c").is_file() else ""
    h_text = (d / "pinmux.h").read_text(encoding="utf-8", errors="ignore") if (d / "pinmux.h").is_file() else ""
    labels: dict[str, str] = {}
    other: list[str] = []
    for line in h_text.splitlines():
        m = re.match(r"\s*#define\s+(\w+)\s+IOC_PAD_(P[A-Z]\d\d)\s*$", line)
        if m:
            labels[m.group(1)] = m.group(2)
        elif re.match(r"\s*#define\s+\w+", line) and not re.match(r"\s*#define\s+HPM_PINMUX_H\b", line):
            other.append(line.strip())
    prototypes = {m.group(1): m.group(2).strip() for m in re.finditer(r"void\s+(\w+)\s*\(([^)]*)\)\s*;", _strip_comments(h_text))}
    functions, order = _extract_functions(c_text)
    for name, body in functions.items():
        m = re.search(r"\b" + re.escape(name) + r"\s*\(([^)]*)\)", body)
        if m:
            prototypes.setdefault(name, " ".join(m.group(1).split()))

    def pad_of(ref: str) -> str:
        m = re.match(r"IOC_PAD_(P[A-Z]\d\d)$", ref)
        return m.group(1) if m else labels.get(ref, "")

    active: dict[tuple[str, str], str] = {}
    commented: set[tuple[str, str]] = set()
    pad_ctl: dict[str, list[str]] = {}
    for line in c_text.splitlines():
        s = line.strip()
        if s.startswith("//"):
            m = _FUNC_CTL_RE.search(s[2:])
            if m:
                commented.add((m.group(2), m.group(3)))
    clean = re.sub(r"\s+", " ", _strip_comments(c_text))
    for m in _FUNC_CTL_RE.finditer(clean):
        key = (m.group(2), m.group(3))
        extra = m.group(4).strip()
        active[key] = f" {extra}" if extra else ""
    for m in _PAD_CTL_RE.finditer(clean):
        pad = pad_of(m.group(1))
        if pad:
            pad_ctl.setdefault(pad, []).append(m.group(2).strip())
    inc = lambda t: [ln.strip() for ln in t.splitlines() if ln.strip().startswith("#include")]  # noqa: E731
    return ExistingPinmux(labels, inc(h_text), inc(c_text), prototypes, functions, order, active, commented, pad_ctl, other)


# ----------------------------------------------------------------------
# 生成
# ----------------------------------------------------------------------
@dataclass
class PinmuxResult:
    pinmux_c: str
    pinmux_h: str
    generated_functions: list[str]
    kept_functions: list[str]
    added: list[str] = field(default_factory=list)  # 引脚文件里有、原 pinmux.c 没有
    removed: list[str] = field(default_factory=list)  # 原 pinmux.c 有、引脚文件里没有（会被删除）
    kept_commented: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # 不生成的外设（保留原实现）
    warnings: list[str] = field(default_factory=list)
    board_c: Optional[str] = None  # 需要同步修改 board.c 时的新内容

    @property
    def summary(self) -> str:
        lines = [f"生成函数：{', '.join(self.generated_functions) or '无'}", f"保留原实现：{', '.join(self.kept_functions) or '无'}"]
        if self.added:
            lines.append("新增引脚：\n  " + "\n  ".join(self.added))
        if self.removed:
            lines.append("将删除的引脚（引脚文件里没有）：\n  " + "\n  ".join(self.removed))
        if self.kept_commented:
            lines.append("保持注释（原 pinmux.c 中已注释掉）：\n  " + "\n  ".join(self.kept_commented))
        if self.skipped:
            lines.append("未生成（GPIO / 其它外设沿用原 pinmux.c 与引脚别名）：" + ", ".join(self.skipped))
        if self.board_c is not None:
            lines.append("board.c：原有的同名分发函数已用 #if 0 停用，改用 pinmux.c 中生成的版本")
        if self.warnings:
            lines.append("注意：\n  " + "\n  ".join(self.warnings))
        return "\n".join(lines)


def _default_extra(group: str, signal: str) -> str:
    if group == "I2C":
        return " | IOC_PAD_FUNC_CTL_LOOP_BACK_MASK"
    if group == "SPI" and signal.endswith("_SCLK"):
        return " | IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1)"
    return ""


_PAD_CTL_FIELDS = {"PE", "PS", "OD", "SMT", "MS", "KE", "HYS", "PRS", "SPD", "SR", "DS"}


def _pad_ctl_from_hpmpc(pad_ctls: dict, soc: str) -> tuple[str, list[str]]:
    """返回 (PAD_CTL 表达式, 警告)。DS 写成 "v1:x" 的版本化取值与代码值没有固定对应关系，不自动换算。"""
    parts: list[str] = []
    warns: list[str] = []
    pe_on = False
    for k, v in pad_ctls.items():
        f = str(k).upper()
        if f not in _PAD_CTL_FIELDS:
            continue
        try:
            n = int(str(v), 0)
        except ValueError:
            warns.append(f"{f}={v} 不是数值，未生成（请在 pinmux.c 里手动设置）")
            continue
        parts.append(f"IOC_PAD_PAD_CTL_{f}_SET({n})")
        pe_on = pe_on or (f == "PE" and n == 1)
    # HPM67xx 勘误 E00029：PE=1 时 PAD_CTL 的 bit[3] 必须为 1（SDK 1.13 的 hpm6750evk2 也是这样写的）
    if pe_on and soc.upper().startswith(("HPM67", "HPM64")):
        parts.append("0x08")
    return " | ".join(parts), warns


def _loop_back(pad_ctls: dict) -> bool:
    return str(pad_ctls.get("LOOP_BACK", pad_ctls.get("loop_back", ""))) == "1"


def _board_c_functions(board_dir: Path) -> set[str]:
    p = board_dir / "board.c"
    if not p.is_file():
        return set()
    funcs, _ = _extract_functions(p.read_text(encoding="utf-8", errors="ignore"))
    return set(funcs)


def _disable_in_board_c(board_dir: Path, names: list[str]) -> str:
    """SDK 1.12+ 的板卡在 board.c 里也定义了 init_uart_pins 等分发函数；改由 pinmux.c 生成时用 #if 0 包住原定义。"""
    p = board_dir / "board.c"
    text = p.read_text(encoding="utf-8", errors="ignore")
    funcs, _ = _extract_functions(text)
    for n in names:
        body = funcs.get(n)
        if body and body in text:
            text = text.replace(body, f"#if 0 /* {n} 已由 pinmux.c 中根据引脚文件生成的版本替代（STM32 VS Code 工具箱） */\n{body}\n#endif", 1)
    return text


def _console_uart(board_dir: Path) -> str:
    h = board_dir / "board.h"
    if not h.is_file():
        return ""
    m = re.search(r"#define\s+BOARD_CONSOLE(?:_UART)?_BASE\s+\(?\s*(?:\(\w+\s*\*\)\s*)?HPM_(UART\d+)", h.read_text(encoding="utf-8", errors="ignore"))
    return m.group(1) if m else ""


def generate_pinmux(
    hpmpc: HpmpcFile,
    board_dir: Path | str,
    sdk_base: Path | str,
    board_soc: str = "",
    clear_funcs: Optional[set[str]] = None,
) -> PinmuxResult:
    """clear_funcs：原来有、这次一个引脚都不分配的外设函数，生成空函数体（board.c 仍会调用它们）。"""
    board_dir = Path(board_dir)
    if board_soc and hpmpc.soc and hpmpc.soc != board_soc.upper():
        raise ValueError(f"引脚文件的芯片是 {hpmpc.soc}，板卡方案的芯片是 {board_soc}，不能混用")
    soc = hpmpc.soc or board_soc
    macros = load_soc_macros(sdk_base, soc)
    old = parse_existing_pinmux(board_dir)
    res = PinmuxResult("", "", [], [])

    # 每个引脚只能有一个功能
    by_func: dict[str, dict[str, list[PinSel]]] = {}
    skipped_groups: set[str] = set()
    errors: list[str] = []
    for p in hpmpc.pins:
        if p.group not in PERIPH_FUNCS:
            skipped_groups.add(p.group)
            continue
        macro = f"IOC_{p.pad}_FUNC_CTL_{p.signal}"
        if macro not in macros.func_ctl:
            errors.append(f"{p.pad} {p.raw_signal}：SDK 中没有 {macro}")
            continue
        inst = f"HPM_{p.instance}"
        if inst not in macros.instances:
            errors.append(f"{p.pad} {p.raw_signal}：SDK 中没有外设实例 {inst}")
            continue
        fname = PERIPH_FUNCS[p.group][0]
        by_func.setdefault(fname, {}).setdefault(p.instance, []).append(p)
    if errors:
        raise ValueError("引脚文件中有 SDK 不认识的引脚功能（请确认 sdk_env 版本与芯片）：\n" + "\n".join(errors))

    # 引脚别名：原 pinmux.h 为基础；引脚文件里外设引脚的别名覆盖它；GPIO 等沿用原实现的别名不改，避免悄悄改掉原函数用的引脚
    alias: dict[str, str] = dict(old.labels)
    gen_pads = {p.pad for p in hpmpc.pins if p.group in PERIPH_FUNCS}
    kept_text = "\n".join(body for name, body in old.functions.items() if PERIPH_FUNCS and name not in {f for f, _t in PERIPH_FUNCS.values()})
    for pad, lab in hpmpc.labels.items():
        if not re.match(r"^[A-Za-z_]\w*$", lab):
            continue
        prev = alias.get(lab)
        if prev is None:
            alias[lab] = pad
        elif prev != pad:
            used_by_kept = re.search(rf"\b{re.escape(lab)}\b", kept_text) is not None
            if pad in gen_pads and not used_by_kept:
                alias[lab] = pad
            else:
                res.warnings.append(f"别名 {lab}：引脚文件中是 {pad}，原 pinmux.h 是 {prev}；沿用原定义（{'原有函数仍在使用' if used_by_kept else 'GPIO 部分不由引脚文件生成'}）")

    by_pad: dict[str, list[str]] = {}
    for lab, pad in alias.items():
        by_pad.setdefault(pad, []).append(lab)

    def ref(p: PinSel) -> str:
        if p.label and alias.get(p.label) == p.pad:
            return p.label
        # 引脚文件没给别名时，沿用原 pinmux.h 里指向同一引脚的别名（优先名字里含该外设实例的）
        labs = by_pad.get(p.pad, [])
        if labs:
            return next((x for x in labs if x.upper().startswith(p.instance)), labs[0])
        return f"IOC_PAD_{p.pad}"

    new_keys: set[tuple[str, str]] = set()
    bodies: dict[str, str] = {}
    for fname in [f for f in _FUNC_ORDER if f in by_func]:
        insts = by_func[fname]
        group0 = next(iter(insts.values()))[0].group
        params = old.prototypes.get(fname) or f"{PERIPH_FUNCS[group0][1]} *ptr"
        pname = params.split("*")[-1].strip() if "*" in params else "ptr"
        lines = [f"void {fname}({params})", "{"]
        for i, (inst, pins) in enumerate(sorted(insts.items(), key=lambda kv: (len(kv[0]), kv[0]))):
            lines.append(f"    {'if' if i == 0 else '} else if'} ({pname} == HPM_{inst}) {{")
            for p in sorted(pins, key=lambda x: x.signal):
                key = (p.pad, p.signal)
                new_keys.add(key)
                stmt = f"HPM_IOC->PAD[{ref(p)}].FUNC_CTL = IOC_{p.pad}_FUNC_CTL_{p.signal}"
                if key in old.commented and key not in old.active:
                    lines.append(f"        // {stmt};  /* 原 pinmux.c 中已注释，保持 */")
                    res.kept_commented.append(f"{p.pad} {p.signal}")
                    continue
                moved_key = (p.moved_from, p.signal) if p.moved_from else None
                if key in old.active:
                    extra = old.active[key]
                elif moved_key in old.active:
                    extra = old.active[moved_key]
                elif _loop_back(p.pad_ctls):
                    extra = " | IOC_PAD_FUNC_CTL_LOOP_BACK_SET(1)"
                else:
                    extra = _default_extra(p.group, p.signal)
                lines.append(f"        {stmt}{extra};")
                if key not in old.active:
                    if p.moved_from:
                        res.added.append(f"{p.signal}：{p.moved_from} → {p.pad}" + (f"（{p.label}）" if p.label else ""))
                    else:
                        res.added.append(f"{p.pad} → {p.signal}" + (f"（{p.label}）" if p.label else ""))
                ctls = list(old.pad_ctl.get(p.moved_from or p.pad) or []) if (p.moved_from and key not in old.active) else list(old.pad_ctl.get(p.pad) or [])
                if not ctls:
                    expr, warns = _pad_ctl_from_hpmpc(p.pad_ctls, soc)
                    ctls = [expr] if expr else []
                    res.warnings += [f"{p.pad} {p.signal}：{w}" for w in warns]
                if not ctls and p.group == "I2C":
                    ctls = ["IOC_PAD_PAD_CTL_OD_MASK"]
                for c in ctls:
                    lines.append(f"        HPM_IOC->PAD[{ref(p)}].PAD_CTL = {c};")
                # PZ / PY 口还要配置 BIOC / PIOC 第二级复用；不同系列宏名不同（SOC_PZ_04 / SOC_GPIO_Z_04 / SOC_PY_07 / SOC_GPIO_Y_04）
                for port, ctl, has in (("PZ", "BIOC", macros.has_bioc), ("PY", "PIOC", macros.has_pioc)):
                    if not (p.pad.startswith(port) and has):
                        continue
                    num = p.pad[2:]
                    cands = ([f"{ctl}_{p.pad}_FUNC_CTL_{p.next_ioc}"] if p.next_ioc else []) + [
                        f"{ctl}_{p.pad}_FUNC_CTL_SOC_{port}_{num}",
                        f"{ctl}_{p.pad}_FUNC_CTL_SOC_GPIO_{port[1]}_{num}",
                    ]
                    m2 = next((c for c in cands if c in macros.func_ctl), "")
                    if m2:
                        lines.append(f"        HPM_{ctl}->PAD[IOC_PAD_{p.pad}].FUNC_CTL = {m2};")
                    else:
                        res.warnings.append(f"{p.pad}：SDK 中找不到 {ctl} 的 SOC 复用宏，未配置 {ctl}（该引脚可能不工作）")
        lines += ["    }", "}"]
        bodies[fname] = "\n".join(lines)
        res.generated_functions.append(fname)

    moved_away = {(p.moved_from, p.signal) for p in hpmpc.pins if p.moved_from}
    # 原来有、这次一个引脚都不分配的外设函数：保留函数签名，函数体为空
    for fname in sorted(clear_funcs or ()):
        if fname in bodies or fname not in old.functions:
            continue
        params = old.prototypes.get(fname) or "void"
        bodies[fname] = f"void {fname}({params})\n{{\n    /* 引脚表中没有分配任何引脚 */\n    (void){params.split('*')[-1].strip() if '*' in params else '0'};\n}}"
        res.generated_functions.append(fname)
    # 被重新生成的函数里，原来有、现在没有的引脚
    regen_groups = {g for g, (f, _t) in PERIPH_FUNCS.items() if f in bodies}
    for (pad, sig) in sorted(old.active):
        grp = re.match(r"[A-Z]+", sig).group(0) if re.match(r"[A-Z]+", sig) else ""
        if grp in regen_groups and (pad, sig) not in new_keys and (pad, sig) not in moved_away:
            res.removed.append(f"{pad} {sig}")

    kept = [f for f in old.func_order if f not in bodies]
    res.kept_functions = kept
    clash = [f for f in bodies if f in _board_c_functions(board_dir)]
    if clash:
        res.board_c = _disable_in_board_c(board_dir, clash)
    res.skipped = sorted(skipped_groups)
    uart = _console_uart(board_dir)
    if uart and "init_uart_pins" in bodies and uart not in by_func.get("init_uart_pins", {}):
        res.warnings.append(f"board.h 的调试串口是 {uart}，但引脚文件里没有 {uart} 的引脚，printf 将没有输出")

    # pinmux.h：引脚别名（userLabels 优先，其次原文件里的别名）+ 原有其它宏 + 函数原型
    all_funcs = [f for f in _FUNC_ORDER if f in bodies] + kept
    protos = []
    for f in all_funcs:
        params = old.prototypes.get(f)
        if params is None:
            m = re.match(r"void\s+\w+\s*\(([^)]*)\)", bodies.get(f, ""))
            params = m.group(1) if m else "void"
        protos.append(f"void {f}({params or 'void'});")
    inc_h = old.includes_h or ['#include "board.h"']
    h = [
        "/* 由 STM32 VS Code 工具箱根据 " + Path(hpmpc.path).name + " 生成；引脚别名来自引脚文件的 userLabels。 */",
        "#ifndef HPM_PINMUX_H",
        "#define HPM_PINMUX_H",
        "",
        *inc_h,
        "",
        *[f"#define {lab} IOC_PAD_{pad}" for lab, pad in alias.items()],
        "",
        *old.other_macros,
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        *protos,
        "",
        "#ifdef __cplusplus",
        "}",
        "#endif",
        "#endif /* HPM_PINMUX_H */",
        "",
    ]
    inc_c = old.includes_c or ['#include "board.h"', '#include "pinmux.h"']
    if not any("pinmux.h" in i for i in inc_c):
        inc_c.append('#include "pinmux.h"')
    c = [
        "/*",
        f" * 由 STM32 VS Code 工具箱根据 {Path(hpmpc.path).name}（{hpmpc.soc} {hpmpc.package}）生成。",
        f" * 生成的函数：{', '.join(res.generated_functions) or '无'}；其余函数保留自原 pinmux.c。",
        " * 修改引脚请用 HPM Pinmux Tool 编辑 .hpmpc 后在工具箱里重新生成。",
        " */",
        "",
        *inc_c,
        "",
    ]
    for f in all_funcs:
        c += [bodies.get(f) or old.functions[f], ""]
    res.pinmux_c = "\n".join(c)
    res.pinmux_h = "\n".join(h)
    return res


__all__ = [
    "ExistingPinmux",
    "HpmpcFile",
    "PERIPH_FUNCS",
    "PinSel",
    "PinmuxResult",
    "SocMacros",
    "generate_pinmux",
    "load_soc_macros",
    "parse_existing_pinmux",
    "parse_hpmpc",
]
