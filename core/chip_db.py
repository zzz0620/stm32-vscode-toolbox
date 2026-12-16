"""STM32 系列 → OpenOCD target 脚本 / Cortex-M 内核 / 浮点 ABI 的单一事实源。

匹配按「前缀越长越优先」的顺序排列（例如 STM32WBA 必须排在 STM32WB 之前）。
无法识别的系列返回空字符串，由调用方明确报错，绝不默认猜成 Cortex-M4 硬浮点。
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CoreProfile:
    mcpu: str
    fpu: str  # 空字符串表示软浮点
    float_abi: str  # "hard" | "soft"
    lib_suffix: str  # CMSIS-DSP 官方静态库命名后缀，例如 M4lf

    @property
    def gcc_flags(self) -> list[str]:
        flags = [f"-mcpu={self.mcpu}", "-mthumb", f"-mfloat-abi={self.float_abi}"]
        if self.fpu:
            flags.insert(1, f"-mfpu={self.fpu}")
        return flags


# (系列前缀, OpenOCD target 脚本, 内核配置)
_M0 = CoreProfile("cortex-m0", "", "soft", "M0l")
_M0P = CoreProfile("cortex-m0plus", "", "soft", "M0plusl")
_M3 = CoreProfile("cortex-m3", "", "soft", "M3l")
_M4F = CoreProfile("cortex-m4", "fpv4-sp-d16", "hard", "M4lf")
_M4 = CoreProfile("cortex-m4", "", "soft", "M4l")  # STM32WL 的 M4 内核不带 FPU
_M7SP = CoreProfile("cortex-m7", "fpv5-sp-d16", "hard", "M7lfsp")
_M7DP = CoreProfile("cortex-m7", "fpv5-d16", "hard", "M7lfdp")
_M33F = CoreProfile("cortex-m33", "fpv5-sp-d16", "hard", "M33lf")
_M55F = CoreProfile("cortex-m55", "auto", "hard", "M55lf")

SERIES_TABLE: list[tuple[str, str, CoreProfile]] = [
    ("STM32H7R", "target/stm32h7x.cfg", _M7DP),
    ("STM32H7S", "target/stm32h7x.cfg", _M7DP),
    ("STM32H7", "target/stm32h7x.cfg", _M7DP),
    ("STM32F76", "target/stm32f7x.cfg", _M7DP),
    ("STM32F77", "target/stm32f7x.cfg", _M7DP),
    ("STM32F7", "target/stm32f7x.cfg", _M7SP),
    ("STM32H5", "target/stm32h5x.cfg", _M33F),
    ("STM32N6", "target/stm32n6x.cfg", _M55F),
    ("STM32F4", "target/stm32f4x.cfg", _M4F),
    ("STM32F3", "target/stm32f3x.cfg", _M4F),
    ("STM32G4", "target/stm32g4x.cfg", _M4F),
    ("STM32L4", "target/stm32l4x.cfg", _M4F),
    ("STM32WBA", "target/stm32wbax.cfg", _M33F),
    ("STM32WB0", "target/stm32wb0x.cfg", _M0P),
    ("STM32WB", "target/stm32wbx.cfg", _M4F),
    ("STM32WL", "target/stm32wlx.cfg", _M4),
    ("STM32L5", "target/stm32l5x.cfg", _M33F),
    ("STM32U5", "target/stm32u5x.cfg", _M33F),
    ("STM32U3", "target/stm32u3x.cfg", _M33F),
    ("STM32F1", "target/stm32f1x.cfg", _M3),
    ("STM32F2", "target/stm32f2x.cfg", _M3),
    ("STM32L1", "target/stm32l1.cfg", _M3),
    ("STM32F0", "target/stm32f0x.cfg", _M0),
    ("STM32G0", "target/stm32g0x.cfg", _M0P),
    ("STM32C0", "target/stm32c0x.cfg", _M0P),
    ("STM32L0", "target/stm32l0.cfg", _M0P),
    ("STM32U0", "target/stm32u0x.cfg", _M0P),
]

PROFILES_BY_MCPU: dict[str, CoreProfile] = {
    "cortex-m0": _M0,
    "cortex-m0plus": _M0P,
    "cortex-m3": _M3,
    "cortex-m4": _M4F,
    "cortex-m7": _M7DP,
    "cortex-m33": _M33F,
    "cortex-m55": _M55F,
}


def _normalize(device: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", device.upper())


def _lookup(device: str) -> tuple[str, CoreProfile] | None:
    key = _normalize(device)
    for prefix, target, prof in SERIES_TABLE:
        if key.startswith(prefix) or prefix in key:
            return target, prof
    return None


def guess_openocd_target(hint: str) -> str:
    """返回 OpenOCD target 脚本；无法识别时返回空字符串。"""
    hit = _lookup(hint)
    return hit[0] if hit else ""


def guess_core_profile(device: str) -> CoreProfile | None:
    hit = _lookup(device)
    return hit[1] if hit else None


def guess_mcpu(device: str) -> str:
    """返回 GCC -mcpu 值；无法识别时返回空字符串（调用方需明确提示用户）。"""
    prof = guess_core_profile(device)
    return prof.mcpu if prof else ""


def profile_from_flags(mcpu: str, fpu: str = "", float_abi: str = "") -> CoreProfile | None:
    """根据工程实际编译参数构造内核配置（优先于按芯片名猜测）。"""
    mcpu = mcpu.strip().lower()
    base = PROFILES_BY_MCPU.get(mcpu.split("+")[0])
    if base is None:
        return None
    core_tag = _CORE_TAG[mcpu.split("+")[0]]
    abi = (float_abi or base.float_abi).strip().lower()
    if abi == "soft" or (not base.fpu and not fpu):
        return CoreProfile(mcpu, "", "soft", f"{core_tag}l")
    fpu_val = (fpu or base.fpu or "auto").strip().lower()
    suffix = base.lib_suffix
    if core_tag == "M7":
        suffix = "M7lfdp" if fpu_val == "fpv5-d16" else "M7lfsp"
    return CoreProfile(mcpu, fpu_val, abi, suffix)


_CORE_TAG = {
    "cortex-m0": "M0",
    "cortex-m0plus": "M0plus",
    "cortex-m3": "M3",
    "cortex-m4": "M4",
    "cortex-m7": "M7",
    "cortex-m33": "M33",
    "cortex-m55": "M55",
}
