"""独立固件烧录与芯片急救（flash / connect_under_reset / mass_erase / chip_info）。"""

from __future__ import annotations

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


ACTION_TITLES = {
    "flash": "固件烧录并校验复位",
    "connect_under_reset": "复位状态连接探测 (Connect Under Reset)",
    "mass_erase": "全片擦除救砖 (Mass Erase，全部 Flash bank)",
    "chip_info": "读取芯片 Flash 与内核信息",
}


def build_openocd_command(
    openocd_path: str,
    action: str,
    interface_cfg: str,
    target_cfg: str,
    firmware_path: str = "",
    bin_addr: str = "0x08000000",
    scripts_dir: str = "",
    board_cfg: str = "",
) -> list[str]:
    """拼装 OpenOCD 命令行（不执行），参数非法时抛出 ValueError。"""
    cmd: list[str] = [str(openocd_path)]
    if scripts_dir and Path(scripts_dir).is_dir():
        cmd.extend(["-s", scripts_dir])
    cmd.extend(["-f", interface_cfg, "-f", target_cfg])
    if board_cfg:
        cmd.extend(["-f", board_cfg])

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


def run_openocd_firmware_op(
    openocd_path: str,
    action: str,
    interface_cfg: str,
    target_cfg: str,
    firmware_path: str = "",
    bin_addr: str = "0x08000000",
    scripts_dir: str = "",
    board_cfg: str = "",
    timeout: float = 60.0,
    cancel: Optional[CancelToken] = None,
) -> FirmwareOpResult:
    """执行独立固件烧录与芯片急救。"""
    if not Path(openocd_path).is_file():
        return FirmwareOpResult(False, action, f"OpenOCD 路径无效：{openocd_path}", "", "")
    try:
        cmd = build_openocd_command(openocd_path, action, interface_cfg, target_cfg, firmware_path, bin_addr, scripts_dir, board_cfg)
    except ValueError as exc:
        return FirmwareOpResult(False, action, str(exc), "", "")

    cmd_str = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    res = run_process(cmd, timeout=timeout, cancel=cancel)
    raw = res.combined
    title = ACTION_TITLES.get(action, action)
    if res.timed_out:
        return FirmwareOpResult(False, action, f"{title}超时（>{timeout}s），请检查硬件连接与供电。", cmd_str, raw)
    if res.returncode == -2:
        return FirmwareOpResult(False, action, f"启动 OpenOCD 失败：{res.stderr}", cmd_str, raw)

    ok = res.returncode == 0
    if ok:
        summary = f"{title}成功。"
        if action == "mass_erase" and "stm32h7x.cfg" in target_cfg.lower():
            summary += "（提示：2MB 双 bank 的 H7 型号请改用 target/stm32h7x_dual_bank.cfg，才能同时擦除 bank 2）"
    else:
        low = raw.lower()
        if "unable to find" in low or "open failed" in low:
            summary = f"{title}失败：未检测到下载器或驱动异常。"
        elif "error connecting dp" in low or "init mode failed" in low:
            summary = f"{title}失败：已连上下载器但无法连接目标芯片（请检查供电/SWD 线或按住 RESET 键重试）。"
        elif "can't find" in low and ".cfg" in low:
            summary = f"{title}失败：OpenOCD 找不到指定的 .cfg 脚本（请确认使用完整版 OpenOCD）。"
        else:
            summary = f"{title}失败（退出码 {res.returncode}），请查看下方日志。"
    return FirmwareOpResult(ok=ok, action=action, summary=summary, command=cmd_str, raw_output=raw)
