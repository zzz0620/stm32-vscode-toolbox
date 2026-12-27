"""独立烧录、连接测试与芯片急救（STM32 / 先楫 HPM 通用），并把 OpenOCD 报错翻译成可操作的中文诊断。

STM32 与 HPM 的 OpenOCD 用法差别：
- STM32：``-f interface/xxx.cfg -f target/stm32xxx.cfg``，Flash 驱动在 target 脚本里；
- HPM：``-s <hpm_sdk>/boards/openocd -f probes/xxx.cfg -f soc/xxx.cfg -f boards/xxx.cfg``。
  Flash 是外挂 QSPI（XPI），``flash bank xpi0 hpm_xpi ...`` 定义在 **板卡** 脚本里，不带板卡脚本就找不到 Flash；
  HPM 的 RISC-V 调试口只有 JTAG（probes/cmsis_dap.cfg 里 ``transport select jtag``），只支持 SWD 的 DAPLink 固件连不上。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.proc import CancelToken, run_process
from core.vscode_workspace import tcl_brace

# 遍历目标上定义的全部 Flash bank 逐个整片擦除（H7/G4 等双 bank 型号不会只擦 bank 0）
_ERASE_ALL_BANKS_TCL = (
    "set _n [llength [flash list]]; "
    "for {set _i 0} {$_i < $_n} {incr _i} { flash erase_sector $_i 0 last }"
)


@dataclass
class FirmwareOpResult:
    ok: bool
    action: str
    summary: str
    command: str
    raw_output: str
    hint: str = ""  # 失败时的排查建议（diagnose_openocd_output）


@dataclass
class HandshakeResult:
    status: str  # "CONNECTED" | "PROBE_ONLY" | "NO_PROBE" | "ERROR"
    summary: str
    detail: str
    command: str
    raw_output: str


ACTION_TITLES = {
    "flash": "固件烧录并校验复位",
    "connect_under_reset": "复位状态连接探测 (Connect Under Reset)",
    "mass_erase": "全片擦除救砖 (Mass Erase，全部 Flash bank)",
    "chip_info": "读取芯片 Flash 与内核信息",
}


def is_hpm_config(target_cfg: str) -> bool:
    t = target_cfg.replace("\\", "/").lower()
    return "soc/hpm" in t or t.startswith("hpm")


def openocd_base_command(openocd_path: str, interface_cfg: str, target_cfg: str, scripts_dir: str, board_cfg: str, adapter_khz: int, extra_search: str) -> list[str]:
    cmd: list[str] = [str(openocd_path)]
    for d in (scripts_dir, extra_search):
        if d and Path(d).is_dir():
            cmd.extend(["-s", d])
    cmd.extend(["-f", interface_cfg, "-f", target_cfg])
    if board_cfg:
        cmd.extend(["-f", board_cfg])
    if adapter_khz:
        # 放在全部 -f 之后：覆盖下载器脚本里的默认速率（HPM probes/cmsis_dap.cfg 写的是 8000 kHz）
        cmd.extend(["-c", f"adapter speed {int(adapter_khz)}"])
    return cmd


def build_openocd_command(
    openocd_path: str,
    action: str,
    interface_cfg: str,
    target_cfg: str,
    firmware_path: str = "",
    bin_addr: str = "0x08000000",
    scripts_dir: str = "",
    board_cfg: str = "",
    adapter_khz: int = 0,
    extra_search: str = "",
) -> list[str]:
    """拼装 OpenOCD 命令行（不执行），参数非法时抛出 ValueError。"""
    hpm = is_hpm_config(target_cfg)
    if hpm and action in ("flash", "mass_erase", "chip_info") and not board_cfg:
        raise ValueError("先楫 HPM 的 Flash 定义在板卡脚本（boards/<板卡>.cfg）里，请选择板卡脚本")
    cmd = openocd_base_command(openocd_path, interface_cfg, target_cfg, scripts_dir, board_cfg, adapter_khz, extra_search)

    is_stm32 = "stm32" in target_cfg.lower()
    if action == "flash":
        fw = Path(firmware_path)
        if not fw.is_file():
            raise ValueError(f"未找到固件文件：{firmware_path}")
        fw_posix = str(fw.resolve()).replace("\\", "/")
        if fw.suffix.lower() == ".bin":
            addr = bin_addr.strip()
            if not addr:
                raise ValueError(".bin 固件必须填写烧录起始地址")
            int(addr, 0)  # 校验地址格式
            prog = f"program {tcl_brace(fw_posix)} {addr} verify reset exit"
        else:
            prog = f"program {tcl_brace(fw_posix)} verify reset exit"
        cmd.extend(["-c", prog])
    elif action == "connect_under_reset":
        if is_stm32:
            cmd.extend(["-c", "reset_config srst_only srst_nogate connect_assert_srst; init; targets; shutdown"])
        else:
            cmd.extend(["-c", "init; reset halt; targets; shutdown"])
    elif action == "mass_erase":
        prefix = "reset_config srst_only srst_nogate connect_assert_srst; " if is_stm32 else ""
        cmd.extend(["-c", f"{prefix}init; reset halt; {_ERASE_ALL_BANKS_TCL}; reset run; shutdown"])
    elif action == "chip_info":
        cmd.extend(["-c", "init; targets; flash banks; flash info 0; shutdown"])
    else:
        raise ValueError(f"未知操作类型：{action}")
    return cmd


# ----------------------------------------------------------------------
# 报错诊断
# ----------------------------------------------------------------------
_CFG_MISSING = "__cfg_missing__"
_DIAG_RULES: list[tuple[tuple[str, ...], str, str]] = [
    # (输出特征, 适用平台 all/hpm/stm32, 建议)
    (("unable to find a matching cmsis-dap", "unable to open cmsis-dap", "libusb_open() failed", "open failed"), "all",
     "没打开下载器：检查 USB 线与驱动；CMSIS-DAP v2（WinUSB）需要 OpenOCD 0.11 以上，太老的 OpenOCD 只认 v1（HID）。"
     "有另一个程序（SES、Keil、VS Code 调试会话、另一个 OpenOCD）占用下载器时也会这样，先关掉它们。"),
    (("does not support jtag", "doesn't support jtag", "interface does not support", "jtag not supported"), "all",
     "下载器固件不支持 JTAG。先楫 HPM 的调试口只有 JTAG（TCK/TMS/TDI/TDO），只支持 SWD 的 DAPLink 固件连不上，需要刷支持 JTAG 的 CMSIS-DAP 固件。"),
    (("scan chain interrogation failed: all ones", "scan chain interrogation failed: all zeroes", "tdo seems to be stuck"), "all",
     "JTAG 链读回全 1 / 全 0：线没接通。HPM 要接 TCK、TMS、TDI、TDO、GND（以及 nRST），SWD 两根线不够；确认目标板已上电、电平一致（3.3V）。"),
    (("unexpected: 0x", "expected 1 of 1"), "all",
     "读到的 JTAG IDCODE 不对：信号质量差。把下载器速率降到 1000 kHz 或更低（HPM 默认脚本写的是 8000 kHz，杜邦线 / 长排线跑不了），缩短连线并接好 GND。"),
    (("no flash bank found", "flash bank not found"), "all",
     "OpenOCD 里没有对应地址的 Flash：HPM 需要带板卡脚本（boards/<板卡>.cfg，里面定义 flash bank xpi0）；自定义板卡请用工程 boards/ 里的 .cfg。"),
    (("verify failed", "contents differ", "checksum mismatch", "failed erasing", "failed to write", "flash write failed", "program failed"), "all",
     "写入或校验失败：先降低下载器速率（1000 kHz）再试；HPM 自定义板卡还要确认板卡 .cfg 里 flash bank 的 option0/option1 与实际的 QSPI Flash 型号、引脚组一致（拷评估板的 cfg 不一定对）；最后检查供电是否稳定。"),
    (("couldn't halt", "unable to halt", "timed out while waiting for target halted", "target not halted", "failed to halt"), "all",
     "芯片停不下来：程序可能跑飞或进了低功耗。用「复位连接探测」，或接上 nRST 线后重试；仍不行就全片擦除。"),
    (("error connecting dp", "init mode failed", "dp initialization failed"), "stm32",
     "连上了下载器但连不上芯片：检查 SWDIO/SWCLK/GND 与目标板 3.3V 供电，或按住 RESET 用「复位连接探测」。"),
    # 只匹配真正的复位报错：OpenOCD 启动时总会打印一行 "srst_only separate srst_gates_jtag ..."，不能用 "srst" 这种宽泛关键字
    (("srst assert failed", "failed to assert srst", "timed out while waiting for target to reset", "reset timed out", "failed to deassert srst"), "hpm",
     "复位相关报错：HPM 的下载器脚本是 reset_config srst_only，需要下载器的 nRST 接到芯片 RST；没接这根线时复位后可能连不回来。"),
    ((_CFG_MISSING,), "all",
     "找不到 .cfg 脚本：检查 -s 脚本目录（HPM 是 hpm_sdk/boards/openocd）与脚本名是否正确，或换完整版 OpenOCD。"),
]


def diagnose_openocd_output(raw: str, hpm: bool = False) -> str:
    """把 OpenOCD 输出匹配成排查建议（多条时逐行列出）；没有匹配时返回空串。"""
    low = raw.lower()
    out: list[str] = []
    for keys, scope, hint in _DIAG_RULES:
        if (scope == "hpm" and not hpm) or (scope == "stm32" and hpm):
            continue
        if keys == (_CFG_MISSING,):
            hit = "can't find" in low and ".cfg" in low
        else:
            hit = any(k in low for k in keys)
        if hit and hint not in out:
            out.append(hint)
    return "\n".join(f"- {h}" for h in out)


def _quote_cmd(cmd: list[str]) -> str:
    return " ".join(f'"{c}"' if " " in c else c for c in cmd)


def run_openocd_firmware_op(
    openocd_path: str,
    action: str,
    interface_cfg: str,
    target_cfg: str,
    firmware_path: str = "",
    bin_addr: str = "0x08000000",
    scripts_dir: str = "",
    board_cfg: str = "",
    timeout: float = 90.0,
    cancel: Optional[CancelToken] = None,
    adapter_khz: int = 0,
    extra_search: str = "",
) -> FirmwareOpResult:
    """执行独立固件烧录与芯片急救。"""
    if not Path(openocd_path).is_file():
        return FirmwareOpResult(False, action, f"OpenOCD 路径无效：{openocd_path}", "", "")
    try:
        cmd = build_openocd_command(openocd_path, action, interface_cfg, target_cfg, firmware_path, bin_addr, scripts_dir, board_cfg, adapter_khz, extra_search)
    except ValueError as exc:
        return FirmwareOpResult(False, action, str(exc), "", "")

    cmd_str = _quote_cmd(cmd)
    res = run_process(cmd, timeout=timeout, cancel=cancel)
    raw = res.combined
    title = ACTION_TITLES.get(action, action)
    hpm = is_hpm_config(target_cfg)
    if res.timed_out:
        return FirmwareOpResult(False, action, f"{title}超时（>{timeout:.0f}s），请检查硬件连接与供电。", cmd_str, raw, diagnose_openocd_output(raw, hpm))
    if res.returncode == -2:
        return FirmwareOpResult(False, action, f"启动 OpenOCD 失败：{res.stderr}", cmd_str, raw)

    ok = res.returncode == 0
    hint = "" if ok else diagnose_openocd_output(raw, hpm)
    if ok:
        summary = f"{title}成功。"
        if action == "mass_erase" and "stm32h7x.cfg" in target_cfg.lower():
            summary += "（提示：2MB 双 bank 的 H7 型号请改用 target/stm32h7x_dual_bank.cfg，才能同时擦除 bank 2）"
    else:
        summary = f"{title}失败（退出码 {res.returncode}）" + ("，排查建议见下方。" if hint else "，请查看下方日志。")
    return FirmwareOpResult(ok=ok, action=action, summary=summary, command=cmd_str, raw_output=raw, hint=hint)


# ----------------------------------------------------------------------
# 只读连接测试（不擦写 Flash）
# ----------------------------------------------------------------------
def test_connection(
    openocd_path: str,
    interface_cfg: str = "interface/cmsis-dap.cfg",
    target_cfg: str = "target/stm32h7x.cfg",
    scripts_dir: str = "",
    board_cfg: str = "",
    adapter_khz: int = 0,
    timeout: float = 10.0,
    cancel: Optional[CancelToken] = None,
    extra_search: str = "",
) -> HandshakeResult:
    """执行 ``init; targets; shutdown``，区分「连上芯片 / 只连上下载器 / 没找到下载器」，附中文排查建议。"""
    exe = Path(openocd_path)
    if not exe.is_file():
        return HandshakeResult("ERROR", "OpenOCD 路径无效", f"未找到可执行文件：{openocd_path}", "", "")
    cmd = openocd_base_command(openocd_path, interface_cfg, target_cfg, scripts_dir, board_cfg, adapter_khz, extra_search)
    cmd.extend(["-c", "init; targets; shutdown"])
    cmd_str = _quote_cmd(cmd)
    res = run_process(cmd, timeout=timeout, cancel=cancel)
    raw = res.combined.strip()
    low = raw.lower()
    hpm = is_hpm_config(target_cfg)
    hint = diagnose_openocd_output(raw, hpm)

    connected_marks = ("cortex", "dpidr", "examined risc-v core", "hart", "halted", "running")
    if res.returncode == 0 and any(k in low for k in connected_marks):
        idm = re.search(r"SWD DPIDR\s+(0x[0-9a-fA-F]+)", raw) or re.search(r"tap/device found:\s+(0x[0-9a-fA-F]+)", raw)
        chip_hint = f"（ID {idm.group(1)}）" if idm else ""
        how = "JTAG" if hpm else "SWD/JTAG"
        return HandshakeResult(
            "CONNECTED",
            f"连上芯片：OpenOCD 与目标握手成功{chip_hint}",
            f"下载器 {interface_cfg} 通过 {how} 与 {target_cfg} 通信正常，可以烧录或调试。",
            cmd_str,
            raw,
        )
    no_probe = ("unable to find a matching cmsis-dap", "open failed", "libusb_error", "no st-link", "cannot find j-link", "unable to open")
    if any(p in low for p in no_probe):
        return HandshakeResult("NO_PROBE", "未检测到下载器", hint or "OpenOCD 没能打开所选 USB 调试器，请检查 USB 连接、驱动与下载器脚本。", cmd_str, raw)
    probe_only = (
        "error connecting dp", "init mode failed", "dp initialization failed", "could not find a target", "examining",
        "cmsis-dap: swd supported", "cmsis-dap: jtag supported", "scan chain interrogation failed", "unexpected: 0x", "clock speed",
    )
    if any(p in low for p in probe_only):
        return HandshakeResult(
            "PROBE_ONLY",
            "只连上下载器，没连上目标芯片",
            hint or "已打开调试器，但无法与芯片通信：检查目标板供电、调试线（HPM 为 JTAG 四线 + GND）与速率。",
            cmd_str,
            raw,
        )
    if "can't find" in low and ".cfg" in low:
        return HandshakeResult("ERROR", "OpenOCD 缺少脚本（路径错误或裁剪版）", hint, cmd_str, raw)
    return HandshakeResult("ERROR", f"握手未通过（退出码 {res.returncode}）", hint or "请展开下方原始日志排查具体报错。", cmd_str, raw)


# ----------------------------------------------------------------------
# HPM 脚本辅助
# ----------------------------------------------------------------------
def list_hpm_scripts(scripts_dir: Path | str) -> tuple[list[str], list[str], list[str]]:
    """hpm_sdk/boards/openocd 下的 (probes, soc, boards) 脚本相对路径。"""
    root = Path(scripts_dir)

    def ls(sub: str, skip: tuple[str, ...] = ()) -> list[str]:
        d = root / sub
        if not d.is_dir():
            return []
        return [f"{sub}/{p.name}" for p in sorted(d.glob("*.cfg")) if not p.name.startswith(skip)]

    return ls("probes"), ls("soc", ("hpm_common", "hpm_reset")), ls("boards")


__all__ = [
    "ACTION_TITLES",
    "FirmwareOpResult",
    "HandshakeResult",
    "build_openocd_command",
    "diagnose_openocd_output",
    "is_hpm_config",
    "list_hpm_scripts",
    "openocd_base_command",
    "run_openocd_firmware_op",
    "test_connection",
]
