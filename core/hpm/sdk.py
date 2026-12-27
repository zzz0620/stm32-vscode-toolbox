"""先楫 sdk_env 探测：hpm_sdk、RISC-V 工具链、HPM OpenOCD 与 Ninja 的位置和版本。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.paths import hpm_sdk_search_roots

HPM_CHIP_CATALOG: dict[str, dict[str, str]] = {
    "HPM6750 (单核 / EVK2)": {
        "board": "hpm6750evk2",
        "soc_cfg": "soc/hpm6750-single-core.cfg",
        "board_cfg": "boards/hpm6750evk2.cfg",
        "desc": "HPM6750 单核模式（推荐日常调试，兼容 EVK2/自定义底板）",
    },
    "HPM6750 (双核 / EVK2)": {
        "board": "hpm6750evk2",
        "soc_cfg": "soc/hpm6750-dual-core.cfg",
        "board_cfg": "boards/hpm6750evk2.cfg",
        "desc": "HPM6750 双核模式（Core0 + Core1 联调）",
    },
    "HPM6750 (EVKMini)": {
        "board": "hpm6750evkmini",
        "soc_cfg": "soc/hpm6750-single-core.cfg",
        "board_cfg": "boards/hpm6750evkmini.cfg",
        "desc": "HPM6750EVKMINI 开发板",
    },
    "HPM5300 / HPM5361": {
        "board": "hpm5300evk",
        "soc_cfg": "soc/hpm5300.cfg",
        "board_cfg": "boards/hpm5300evk.cfg",
        "desc": "HPM5300 高性价比运控系列",
    },
    "HPM6280": {
        "board": "hpm6200evk",
        "soc_cfg": "soc/hpm6280-single-core.cfg",
        "board_cfg": "boards/hpm6200evk.cfg",
        "desc": "HPM6200 工业控制与电机驱动系列",
    },
    "HPM6360": {
        "board": "hpm6300evk",
        "soc_cfg": "soc/hpm6300.cfg",
        "board_cfg": "boards/hpm6300evk.cfg",
        "desc": "HPM6300 高性能单核系列",
    },
    "HPM6800": {
        "board": "hpm6800evk",
        "soc_cfg": "soc/hpm6800.cfg",
        "board_cfg": "boards/hpm6800evk.cfg",
        "desc": "HPM6800 图形显示与多媒体系列",
    },
    "HPM6E00": {
        "board": "hpm6e00evk",
        "soc_cfg": "soc/hpm6e00.cfg",
        "board_cfg": "boards/hpm6e00evk.cfg",
        "desc": "HPM6E00 EtherCAT / 工业以太网系列",
    },
    "HPM6P00": {
        "board": "hpm6p00evk",
        "soc_cfg": "soc/hpm6p00.cfg",
        "board_cfg": "boards/hpm6p00evk.cfg",
        "desc": "HPM6P00 数字电源与高精度运控系列",
    },
}

HPM_PROBES: dict[str, str] = {
    "CMSIS-DAP / DAPLink": "probes/cmsis_dap.cfg",
    "FT2232 (板载调试器)": "probes/ft2232.cfg",
    "J-Link": "probes/jlink.cfg",
}


@dataclass
class HpmSdkInstallation:
    root_dir: str
    version: str
    hpm_sdk_base: str
    toolchain_dir: str
    gcc_exe: str
    gdb_exe: str
    nm_exe: str
    size_exe: str
    openocd_exe: str
    openocd_scripts_dir: str
    ninja_exe: str
    source: str = "Local Scan"

    @property
    def display_label(self) -> str:
        ver = f" v{self.version}" if self.version else ""
        return f"[HPM sdk_env{ver}] {self.root_dir}"


def _read_hpm_version(sdk_env_root: Path) -> str:
    ver_file = sdk_env_root / "hpm_sdk" / "VERSION"
    if ver_file.is_file():
        txt = ver_file.read_text(encoding="utf-8", errors="ignore")
        maj = re.search(r"VERSION_MAJOR\s*=\s*(\d+)", txt)
        min_ = re.search(r"VERSION_MINOR\s*=\s*(\d+)", txt)
        pat = re.search(r"PATCHLEVEL\s*=\s*(\d+)", txt)
        if maj and min_ and pat:
            return f"{maj.group(1)}.{min_.group(1)}.{pat.group(1)}"
    changelog = sdk_env_root / "CHANGELOG.md"
    if changelog.is_file():
        head = changelog.read_text(encoding="utf-8", errors="ignore")[:600]
        m = re.search(r"##\s*\[?([0-9]+\.[0-9]+\.[0-9]+)\]?", head)
        if m:
            return m.group(1)
    return ""


def _find_riscv_gcc(tc_root: Path) -> Optional[Path]:
    """在 toolchains/ 下限深查找 riscv32-unknown-elf-gcc.exe（最多 3 层，避免遍历整个工具链）。"""
    for pattern in ("bin/riscv32-unknown-elf-gcc.exe", "*/bin/riscv32-unknown-elf-gcc.exe", "*/*/bin/riscv32-unknown-elf-gcc.exe"):
        hits = sorted(tc_root.glob(pattern))
        if hits:
            return hits[0]
    return None


def inspect_hpm_sdk_dir(root_dir: Path | str, source: str = "Manual") -> Optional[HpmSdkInstallation]:
    """解析单个先楫 sdk_env 目录，定位 hpm_sdk、RISC-V GCC/GDB 与 HPM OpenOCD。"""
    root = Path(root_dir)
    if not root.is_dir():
        return None
    hpm_sdk = root / "hpm_sdk"
    if not hpm_sdk.is_dir():
        return None

    gcc = _find_riscv_gcc(root / "toolchains") if (root / "toolchains").is_dir() else None
    gcc_exe = str(gcc.resolve()) if gcc else ""
    toolchain_dir = str(gcc.parent.parent.resolve()) if gcc else ""
    bin_dir = gcc.parent if gcc else None

    def _sib(name: str) -> str:
        return str((bin_dir / name).resolve()) if bin_dir and (bin_dir / name).is_file() else ""

    ocd = next((p for p in (root / "tools" / "openocd" / "openocd.exe", root / "tools" / "openocd" / "bin" / "openocd.exe") if p.is_file()), None)
    ninja = next((p for p in (root / "tools" / "ninja" / "ninja.exe", root / "tools" / "ninja" / "bin" / "ninja.exe") if p.is_file()), None)
    scripts = hpm_sdk / "boards" / "openocd"
    return HpmSdkInstallation(
        root_dir=str(root.resolve()),
        version=_read_hpm_version(root),
        hpm_sdk_base=str(hpm_sdk.resolve()),
        toolchain_dir=toolchain_dir,
        gcc_exe=gcc_exe,
        gdb_exe=_sib("riscv32-unknown-elf-gdb.exe"),
        nm_exe=_sib("riscv32-unknown-elf-nm.exe"),
        size_exe=_sib("riscv32-unknown-elf-size.exe"),
        openocd_exe=str(ocd.resolve()) if ocd else "",
        openocd_scripts_dir=str(scripts.resolve()) if scripts.is_dir() else "",
        ninja_exe=str(ninja.resolve()) if ninja else "",
        source=source,
    )


def detect_hpm_sdks(extra_roots: Optional[list[Path | str]] = None) -> list[HpmSdkInstallation]:
    """只读探测本机先楫 sdk_env（HPM_SDK_BASE 环境变量、工具根目录、各固定盘常见目录、PATH 反推）。"""
    candidates: list[tuple[Path, str]] = []
    env_base = os.environ.get("HPM_SDK_BASE", "").strip()
    if env_base:
        p = Path(env_base)
        candidates.append((p.parent if p.name.lower() == "hpm_sdk" else p, "ENV"))
    for er in extra_roots or []:
        candidates.append((Path(er), "Tools Dir"))
    for p in hpm_sdk_search_roots():
        if (p / "hpm_sdk").is_dir():
            candidates.append((p, "Local Scan"))
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        ep = Path(entry.strip().strip('"'))
        if ep.name.lower() == "openocd" and (ep.parent.parent / "hpm_sdk").is_dir():
            candidates.append((ep.parent.parent, "PATH"))

    found: list[HpmSdkInstallation] = []
    seen: set[str] = set()
    for cand, src in candidates:
        inst = inspect_hpm_sdk_dir(cand, source=src)
        if inst is None:
            continue
        key = os.path.normcase(inst.root_dir)
        if key not in seen:
            seen.add(key)
            found.append(inst)

    def _ver_tuple(v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", v)
        return tuple(int(x) for x in nums) if nums else (0,)

    found.sort(key=lambda x: _ver_tuple(x.version), reverse=True)
    return found
