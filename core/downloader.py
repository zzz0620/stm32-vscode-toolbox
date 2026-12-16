"""工具链下载解压、User PATH 安全前置、独立 SVD 芯片库与 Keil Pack 镜像离线安装模块。

安全约束：
1. 默认安装根目录为 E:\\Tools\\，允许用户自选，绝不硬编码 C 盘。
2. PATH 更新仅支持当前用户 User PATH（先自动备份原值，绝不删除已有路径，绝不触碰 Machine PATH）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.backup import BackupManager
from core.env_scanner import CREATE_NO_WINDOW, KeilInstallation, get_raw_user_path

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class ToolDownloadSpec:
    key: str
    display_name: str
    version: str
    url: str
    target_subdir: str
    expected_exe: str
    github_repo: str = ""
    asset_keyword: str = ""
    fallback_url: str = ""
    sha256: str = ""
    description: str = ""


# 国内无代理直连 GitHub Releases 加速镜像前缀（仅在无代理或直连失败时自动回退使用）
GITHUB_DOWNLOAD_MIRRORS: list[str] = [
    "https://gh-proxy.com/{url}",
    "https://ghfast.top/{url}",
]

# 主流稳定版工具链下载源（支持代理直连 + 无代理国内镜像与静态版本兜底）
TOOLCHAIN_CATALOG: list[ToolDownloadSpec] = [
    ToolDownloadSpec(
        key="openocd",
        display_name="xPack OpenOCD",
        version="0.12.0-7",
        url="",
        target_subdir="openocd",
        expected_exe="openocd.exe",
        github_repo="xpack-dev-tools/openocd-xpack",
        asset_keyword="win32-x64.zip",
        fallback_url="https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v0.12.0-7/xpack-openocd-0.12.0-7-win32-x64.zip",
        description="完整版 OpenOCD（含 stm32h7x.cfg / cmsis-dap.cfg 等全系列脚本）",
    ),
    ToolDownloadSpec(
        key="clangd",
        display_name="clangd",
        version="23.1.0 / latest",
        url="",
        target_subdir="clangd",
        expected_exe="clangd.exe",
        github_repo="clangd/clangd",
        asset_keyword="clangd-windows-",
        fallback_url="https://github.com/clangd/clangd/releases/download/23.1.0/clangd-windows-23.1.0.zip",
        description="LLVM clangd C/C++ 语言服务器（自动查最新版，支持无代理镜像兜底）",
    ),
    ToolDownloadSpec(
        key="ninja",
        display_name="Ninja",
        version="1.13.2 / latest",
        url="",
        target_subdir="ninja",
        expected_exe="ninja.exe",
        github_repo="ninja-build/ninja",
        asset_keyword="ninja-win.zip",
        fallback_url="https://github.com/ninja-build/ninja/releases/download/v1.13.2/ninja-win.zip",
        description="极速并行构建器（配合 CMake Preset 使用）",
    ),
    ToolDownloadSpec(
        key="cmake",
        display_name="CMake",
        version="4.5.1 / latest",
        url="",
        target_subdir="cmake",
        expected_exe="cmake.exe",
        github_repo="Kitware/CMake",
        asset_keyword="windows-x86_64.zip",
        fallback_url="https://github.com/Kitware/CMake/releases/download/v4.5.1/cmake-4.5.1-windows-x86_64.zip",
        description="CMake 构建系统（便携 ZIP，无需安装器）",
    ),
    ToolDownloadSpec(
        key="arm-gcc",
        display_name="Arm GNU Toolchain (arm-none-eabi-gcc)",
        version="14.3.Rel1",
        url="https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/arm-gnu-toolchain-14.3.rel1-mingw-w64-i686-arm-none-eabi.zip",
        target_subdir="arm-gnu-toolchain",
        expected_exe="arm-none-eabi-gcc.exe",
        fallback_url="https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/arm-gnu-toolchain-14.3.rel1-mingw-w64-i686-arm-none-eabi.zip",
        description="Arm 官方 GCC 交叉编译器 + GDB（约 300MB，官网国内直连可用）",
    ),
    ToolDownloadSpec(
        key="hpm-sdk-env",
        display_name="先楫 HPM sdk_env (HPM6750 等 RISC-V 全家桶)",
        version="1.13.0 / latest",
        url="",
        target_subdir="hpm_sdk_env",
        expected_exe="riscv32-unknown-elf-gcc.exe",
        github_repo="hpmicro/sdk_env",
        asset_keyword="sdk_env_",
        fallback_url="https://github.com/hpmicro/sdk_env/releases/download/v1.13.0/sdk_env_v1.13.0.zip",
        description="含 hpm_sdk + RISC-V GCC + HPM OpenOCD + Ninja（约 762MB，解压至 <根目录>\\hpm_sdk_env）",
    ),
]

# 开源 cmsis-svd-data 真实 STMicro 文件名映射（已核实 data/STMicro/ 目录）
SVD_CATALOG: dict[str, tuple[str, str]] = {
    "STM32F103": ("STM32F103xx.svd", "data/STMicro/STM32F103xx.svd"),
    "STM32F407": ("STM32F407.svd", "data/STMicro/STM32F407.svd"),
    "STM32F429": ("STM32F429.svd", "data/STMicro/STM32F429.svd"),
    "STM32G474": ("STM32G474xx.svd", "data/STMicro/STM32G474xx.svd"),
    "STM32H743": ("STM32H743x.svd", "data/STMicro/STM32H743x.svd"),
    "STM32H750": ("STM32H750x.svd", "data/STMicro/STM32H750x.svd"),
    "STM32L4R5": ("STM32L4R5.svd", "data/STMicro/STM32L4R5.svd"),
    "STM32U575": ("STM32U575.svd", "data/STMicro/STM32U575.svd"),
}

SVD_RAW_MIRRORS: list[str] = [
    "https://cdn.jsdelivr.net/gh/cmsis-svd/cmsis-svd-data@main/{rel_path}",
    "https://gh-proxy.com/https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/{rel_path}",
    "https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/{rel_path}",
    "https://fastly.jsdelivr.net/gh/cmsis-svd/cmsis-svd-data@main/{rel_path}",
]

# Arm 官方 Open-CMSIS-Pack & ARM-software 镜像库（共 27 项，全部实测核实 .pack 资产，附静态直链兜底）
KEIL_PACK_CATEGORIES: list[str] = [
    "全部",
    "STM32 主流与高性能",
    "STM32 超低功耗与无线",
    "ARM CMSIS 核心与组件",
]

KEIL_PACK_REPOS: dict[str, dict[str, str]] = {
    # --- STM32 主流与高性能 ---
    "STM32H7xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32H7xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32H7xx_DFP/releases/download/v4.1.3/Keil.STM32H7xx_DFP.4.1.3.pack",
        "desc": "STM32H7 高性能（H743/H750/H723 等）",
    },
    "STM32H7RSxx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32H7RSxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32H7RSxx_DFP/releases/download/v1.1.0/Keil.STM32H7RSxx_DFP.1.1.0.pack",
        "desc": "STM32H7R/S 引导型高性能（H7R3/H7S7 等）",
    },
    "STM32H5xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32H5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32H5xx_DFP/releases/download/v2.3.1/Keil.STM32H5xx_DFP.2.3.1.pack",
        "desc": "STM32H5 Cortex-M33 高性能（H563/H503 等）",
    },
    "STM32F4xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F4xx_DFP/releases/download/v3.1.1/Keil.STM32F4xx_DFP.3.1.1.pack",
        "desc": "STM32F4 经典主力（F407/F429/F405/F411 等）",
    },
    "STM32F1xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "",
        "fallback_url": "https://www.keil.com/pack/Keil.STM32F1xx_DFP.2.4.1.pack",
        "desc": "STM32F1 经典入门（F103C8/RB/ZE 等）",
    },
    "STM32G4xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32G4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32G4xx_DFP/releases/download/v2.2.0/Keil.STM32G4xx_DFP.2.2.0.pack",
        "desc": "STM32G4 混合信号与电控（G431/G474 等）",
    },
    "STM32F7xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F7xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F7xx_DFP/releases/download/v3.1.1/Keil.STM32F7xx_DFP.3.1.1.pack",
        "desc": "STM32F7 Cortex-M7（F746/F767 等）",
    },
    "STM32G0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32G0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32G0xx_DFP/releases/download/v2.1.0/Keil.STM32G0xx_DFP.2.1.0.pack",
        "desc": "STM32G0 高性价比 M0+（G030/G070/G0B1 等）",
    },
    "STM32F0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F0xx_DFP/releases/download/v3.1.1/Keil.STM32F0xx_DFP.3.1.1.pack",
        "desc": "STM32F0 入门级 M0（F030/F072 等）",
    },
    "STM32F2xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F2xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F2xx_DFP/releases/download/v3.1.0/Keil.STM32F2xx_DFP.3.1.0.pack",
        "desc": "STM32F2 Cortex-M3（F205/F207 等）",
    },
    "STM32F3xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F3xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F3xx_DFP/releases/download/v3.1.0/Keil.STM32F3xx_DFP.3.1.0.pack",
        "desc": "STM32F3 模拟混合信号（F303/F334 等）",
    },
    "STM32C0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32C0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32C0xx_DFP/releases/download/v2.4.0/Keil.STM32C0xx_DFP.2.4.0.pack",
        "desc": "STM32C0 8位替代低成本 M0+（C011/C031 等）",
    },
    "STM32N6xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32N6xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32N6xx_DFP/releases/download/v1.2.2/Keil.STM32N6xx_DFP.1.2.2.pack",
        "desc": "STM32N6 边缘 AI NPU 旗舰（Cortex-M55）",
    },
    # --- STM32 超低功耗与无线 ---
    "STM32L4xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L4xx_DFP/releases/download/v3.1.0/Keil.STM32L4xx_DFP.3.1.0.pack",
        "desc": "STM32L4 超低功耗主力（L431/L476/L4R5 等）",
    },
    "STM32L0xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L0xx_DFP/releases/download/v3.1.0/Keil.STM32L0xx_DFP.3.1.0.pack",
        "desc": "STM32L0 超低功耗 M0+（L051/L073 等）",
    },
    "STM32L1xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L1xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L1xx_DFP/releases/download/v2.1.0/Keil.STM32L1xx_DFP.2.1.0.pack",
        "desc": "STM32L1 超低功耗 M3（L151/L152 等）",
    },
    "STM32L5xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L5xx_DFP/releases/download/v2.1.0/Keil.STM32L5xx_DFP.2.1.0.pack",
        "desc": "STM32L5 TrustZone 超低功耗 M33",
    },
    "STM32U0xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32U0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32U0xx_DFP/releases/download/v2.2.0/Keil.STM32U0xx_DFP.2.2.0.pack",
        "desc": "STM32U0 新一代超低功耗 M0+",
    },
    "STM32U5xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32U5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32U5xx_DFP/releases/download/v3.2.0/Keil.STM32U5xx_DFP.3.2.0.pack",
        "desc": "STM32U5 高集成超低功耗 M33（U575/U585 等）",
    },
    "STM32WBxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WBxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WBxx_DFP/releases/download/v2.0.1/Keil.STM32WBxx_DFP.2.0.1.pack",
        "desc": "STM32WB 双核 BLE/Zigbee 无线（WB55 等）",
    },
    "STM32WBAxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WBAxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WBAxx_DFP/releases/download/v2.2.0/Keil.STM32WBAxx_DFP.2.2.0.pack",
        "desc": "STM32WBA 新一代 BLE 5.4 无线 M33",
    },
    "STM32WLxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WLxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WLxx_DFP/releases/download/v2.1.0/Keil.STM32WLxx_DFP.2.1.0.pack",
        "desc": "STM32WL Sub-GHz LoRa 无线 SoC",
    },
    # --- ARM CMSIS 核心与组件 ---
    "ARM.CMSIS (v6)": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS_6",
        "fallback_url": "https://github.com/ARM-software/CMSIS_6/releases/download/v6.4.0/ARM.CMSIS.6.4.0.pack",
        "desc": "ARM CMSIS 6 核心包（新版 STM32 DFP 必需基础依赖）",
    },
    "ARM.CMSIS-DSP": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-DSP",
        "fallback_url": "https://github.com/ARM-software/CMSIS-DSP/releases/download/v1.18.0/ARM.CMSIS-DSP.1.18.0.pack",
        "desc": "ARM CMSIS-DSP 数字信号处理与矩阵运算库（FFT/PID/KF）",
    },
    "ARM.CMSIS-FreeRTOS": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-FreeRTOS",
        "fallback_url": "https://github.com/ARM-software/CMSIS-FreeRTOS/releases/download/v11.3.3/ARM.CMSIS-FreeRTOS.11.3.3.pack",
        "desc": "ARM CMSIS-FreeRTOS 官方 Pack（RTOS2 适配）",
    },
    "ARM.CMSIS-Compiler": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-Compiler",
        "fallback_url": "https://github.com/ARM-software/CMSIS-Compiler/releases/download/v2.3.0/ARM.CMSIS-Compiler.2.3.0.pack",
        "desc": "ARM CMSIS-Compiler 标准 I/O 重定向组件",
    },
    "ARM.CMSIS-Driver_STM32": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "Open-CMSIS-Pack/CMSIS-Driver_STM32",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/CMSIS-Driver_STM32/releases/download/v1.5.0/ARM.CMSIS-Driver_STM32.1.5.0.pack",
        "desc": "STM32 CMSIS-Driver 统一外设驱动适配包",
    },
}


def build_opener(proxy_url: str = "") -> urllib.request.OpenerDirector:
    """构建支持显式代理或直连（禁用环境代理）的 urllib opener。"""
    if proxy_url and proxy_url.strip():
        p = proxy_url.strip()
        if "://" not in p:
            p = f"http://{p}"
        handler = urllib.request.ProxyHandler({"http": p, "https": p})
    else:
        # 显式传入空字典关闭默认系统代理，确保界面关闭代理时真正直连
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def _http_get_json(url: str, proxy_url: str = "", timeout: float = 8.0) -> dict:
    opener = build_opener(proxy_url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "STM32-VSCode-Toolbox/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_github_release_asset(
    repo: str,
    asset_keyword: str,
    proxy_url: str = "",
) -> tuple[str, str, str]:
    """查询 GitHub Latest Release，返回 (tag_name, asset_name, download_url)。"""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    data = _http_get_json(api_url, proxy_url=proxy_url)
    tag = str(data.get("tag_name") or "")
    assets = data.get("assets") or []
    kw_low = asset_keyword.lower()
    for asset in assets:
        name = str(asset.get("name") or "")
        if kw_low in name.lower() and not name.lower().endswith(".sha256"):
            return tag, name, str(asset.get("browser_download_url") or "")
    raise RuntimeError(f"在 {repo} ({tag}) 中未找到匹配 '{asset_keyword}' 的资产文件")


def download_file(
    url: str,
    dest_path: Path | str,
    proxy_url: str = "",
    expected_sha256: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    timeout: float = 30.0,
) -> Path:
    """带进度回调与可选 SHA256 校验的文件下载（临时文件落盘后原子重命名）。"""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    opener = build_opener(proxy_url)
    req = urllib.request.Request(url, headers={"User-Agent": "STM32-VSCode-Toolbox/1.0"})

    hasher = hashlib.sha256()
    downloaded = 0
    start_ts = time.monotonic()

    try:
        with opener.open(req, timeout=timeout) as resp, tmp.open("wb") as fp:
            total = int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fp.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    elapsed = max(time.monotonic() - start_ts, 0.001)
                    speed_kb = downloaded / 1024.0 / elapsed
                    speed_str = f"{speed_kb / 1024.0:.2f} MB/s" if speed_kb >= 1024 else f"{speed_kb:.0f} KB/s"
                    progress_cb(downloaded, total, speed_str)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise

    if expected_sha256:
        actual = hasher.hexdigest().lower()
        if actual != expected_sha256.lower():
            tmp.unlink(missing_ok=True)
            raise ValueError(f"SHA256 校验失败：期望 {expected_sha256}，实际 {actual}")

    os.replace(tmp, dest)
    return dest


def expand_download_candidates(url: str, proxy_url: str = "") -> list[str]:
    """按是否启用代理自动生成多源候选下载列表（确保无 VPN 也可自动走国内镜像加速）。"""
    is_github = url.startswith("https://github.com/") or url.startswith("https://raw.githubusercontent.com/")
    if not is_github:
        return [url]
    mirrored = [m.format(url=url) for m in GITHUB_DOWNLOAD_MIRRORS]
    if proxy_url and proxy_url.strip():
        # 有代理时优先官方源，失败再回退镜像
        return [url, *mirrored]
    # 无代理直连时优先国内高速镜像，再回退官方直连
    return [*mirrored, url]


def download_file_with_fallback(
    url: str,
    dest_path: Path | str,
    proxy_url: str = "",
    expected_sha256: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    timeout: float = 25.0,
) -> Path:
    """支持多源自动回退的下载（有代理走官方优先，无代理走镜像优先，确保不开 VPN 也能下）。"""
    candidates = expand_download_candidates(url, proxy_url=proxy_url)
    last_err: Optional[Exception] = None
    for idx, cand_url in enumerate(candidates):
        try:
            if idx > 0 and log_cb:
                log_cb(f"切换到备用源：{cand_url}")
            return download_file(
                url=cand_url,
                dest_path=dest_path,
                proxy_url=proxy_url,
                expected_sha256=expected_sha256,
                progress_cb=progress_cb,
                timeout=timeout,
            )
        except Exception as exc:
            last_err = exc
            if log_cb:
                log_cb(f"当前下载源不可用（{exc}），尝试下一候选源...")
    raise RuntimeError(f"所有下载源均失败：{last_err}")


def _safe_extract_zip(zip_path: Path, extract_dir: Path) -> None:
    """防 Zip-Slip 路径穿越的安全解压。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (extract_dir / member.filename).resolve()
            target.relative_to(root_resolved)  # 若越界会抛出 ValueError
        zf.extractall(extract_dir)


def _locate_executable(search_root: Path, expected_exe: str) -> Optional[Path]:
    """解压后定位目标可执行文件所在路径。"""
    low = expected_exe.lower()
    for path in search_root.rglob("*"):
        if path.is_file() and path.name.lower() == low:
            return path.resolve()
    return None


def download_and_install_tool(
    spec: ToolDownloadSpec,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> Path:
    """下载、校验并解压工具到 `<install_root>/<subdir>`，返回可执行文件所在 bin 目录。"""
    root = Path(install_root)
    cache_dir = root / "_downloads"
    target_dir = root / spec.target_subdir
    cache_dir.mkdir(parents=True, exist_ok=True)

    url = spec.url
    filename = Path(url).name if url else ""
    if not url and spec.github_repo:
        try:
            if log_cb:
                log_cb(f"正在查询 {spec.github_repo} 最新 Release...")
            tag, asset_name, resolved_url = resolve_github_release_asset(
                spec.github_repo, spec.asset_keyword, proxy_url=proxy_url
            )
            url = resolved_url
            filename = asset_name
            if log_cb:
                log_cb(f"匹配到版本 {tag}：{asset_name}")
        except Exception as exc:
            if spec.fallback_url:
                url = spec.fallback_url
                filename = Path(url).name
                if log_cb:
                    log_cb(f"GitHub API 查询失败（{exc}），自动切换稳定版直链兜底：{filename}")
            else:
                raise

    archive_path = cache_dir / (filename or f"{spec.key}.zip")
    if log_cb:
        log_cb(f"开始下载 {spec.display_name}（{'代理' if proxy_url else '无代理直连/镜像'}）：{url}")
    download_file_with_fallback(
        url=url,
        dest_path=archive_path,
        proxy_url=proxy_url,
        expected_sha256=spec.sha256,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if log_cb:
        log_cb(f"下载完成，正在解压到 {target_dir} ...")
    tmp_extract = root / f"_extract_{spec.key}"
    if tmp_extract.exists():
        shutil.rmtree(tmp_extract)
    _safe_extract_zip(archive_path, tmp_extract)
    # 若压缩包内仅包含单一顶层文件夹（如 sdk_env_v1.13.0），自动展平至 target_dir
    children = list(tmp_extract.iterdir())
    src_root = children[0] if (len(children) == 1 and children[0].is_dir()) else tmp_extract
    old_backup = root / f"_old_{spec.key}_{os.getpid()}"
    moved_old = False
    try:
        if target_dir.exists():
            if old_backup.exists():
                shutil.rmtree(old_backup, ignore_errors=True)
            shutil.move(str(target_dir), str(old_backup))
            moved_old = True
        shutil.move(str(src_root), str(target_dir))
    except Exception:
        if moved_old and old_backup.exists() and not target_dir.exists():
            try:
                shutil.move(str(old_backup), str(target_dir))
            except OSError:
                pass
        raise
    finally:
        if moved_old and old_backup.exists():
            shutil.rmtree(old_backup, ignore_errors=True)
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)

    exe_path = _locate_executable(target_dir, spec.expected_exe)
    if exe_path is None:
        raise FileNotFoundError(f"解压完成但未在 {target_dir} 中找到 {spec.expected_exe}")

    if log_cb:
        log_cb(f"安装成功：{exe_path}")
    return exe_path.parent


def build_prepended_user_path(current_user_path: str, prepend_dirs: list[str]) -> str:
    """将指定 bin 目录前置到 User PATH，自动去重并保留全部已有路径（绝不删除已有项）。"""
    existing = [p.strip() for p in current_user_path.split(";") if p.strip()]
    new_list: list[str] = []
    seen: set[str] = set()

    for d in prepend_dirs:
        cleaned = str(Path(d)).rstrip("\\/")
        if not cleaned:
            continue
        key = os.path.normcase(os.path.normpath(cleaned))
        if key not in seen:
            seen.add(key)
            new_list.append(cleaned)

    for item in existing:
        key = os.path.normcase(os.path.normpath(os.path.expandvars(item.strip('"'))))
        if key not in seen:
            seen.add(key)
            new_list.append(item)

    return ";".join(new_list)


def set_user_path_via_dotnet(new_user_path: str) -> None:
    """通过 Windows .NET Environment API 更新当前用户 User PATH（绝不修改 Machine PATH）。"""
    env = os.environ.copy()
    env["STM32_TOOLBOX_NEW_USER_PATH"] = new_user_path
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "[System.Environment]::SetEnvironmentVariable('Path', $env:STM32_TOOLBOX_NEW_USER_PATH, 'User')",
    ]
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15.0,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"更新 User PATH 失败：{proc.stderr.strip() or proc.stdout.strip()}")
    # 去重同步刷新当前进程 PATH，防止同会话重复写入导致进程 PATH 膨胀
    os.environ["PATH"] = build_prepended_user_path(
        os.environ.get("PATH", ""),
        [p for p in new_user_path.split(";") if p.strip()],
    )


def prepend_dirs_to_user_path(
    prepend_dirs: list[str],
    backup_mgr: BackupManager,
    current_path_reader: Callable[[], str] = get_raw_user_path,
    user_path_writer: Callable[[str], None] = set_user_path_via_dotnet,
) -> tuple[str, str]:
    """备份后将指定 bin 目录前置写入当前用户 User PATH，返回 (snapshot_id, new_user_path)。"""
    valid_dirs = [str(Path(d)) for d in prepend_dirs if str(d).strip()]
    if not valid_dirs:
        raise ValueError("未提供需要前置写入的目录")

    old_path = current_path_reader()
    new_path = build_prepended_user_path(old_path, valid_dirs)
    if len(new_path) > 1950:
        raise ValueError(
            f"写入后 User PATH 长度将达到 {len(new_path)} 字符（接近 Windows 2048 字符上限，存在截断风险）。"
            "请先清理旧的无效 User PATH 条目，或改为在 VS Code 全局设置中配置工具绝对路径。"
        )
    snap = backup_mgr.backup_user_path(
        old_path,
        tag="user_path_prepend",
        description=f"前置写入 User PATH: {', '.join(valid_dirs)}",
    )
    user_path_writer(new_path)
    return snap.snapshot_id, new_path


def download_svd_file(
    chip_model: str,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> Path:
    """从开源 cmsis-svd-data 拉取独立 .svd 文件并保存到 `<install_root>/svd/`（支持无代理直连与多镜像回退）。"""
    key = chip_model.strip().upper()
    candidate_rel_paths: list[tuple[str, str]] = []
    if key in SVD_CATALOG:
        candidate_rel_paths.append(SVD_CATALOG[key])
    else:
        base = key[:-4] if key.endswith(".SVD") else key
        for suffix in ("", "x", "xx"):
            fname = f"{base}{suffix}.svd"
            candidate_rel_paths.append((fname, f"data/STMicro/{fname}"))

    svd_dir = Path(install_root) / "svd"
    mirrors = (
        [
            "https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/{rel_path}",
            *[m for m in SVD_RAW_MIRRORS if "raw.githubusercontent.com" not in m or "gh-proxy" in m],
        ]
        if proxy_url
        else SVD_RAW_MIRRORS
    )

    last_err: Optional[Exception] = None
    for filename, rel_path in candidate_rel_paths:
        dest = svd_dir / filename
        for tmpl in mirrors:
            url = tmpl.format(rel_path=rel_path)
            try:
                if log_cb:
                    log_cb(f"正在拉取 SVD：{url}")
                download_file(url=url, dest_path=dest, proxy_url=proxy_url, progress_cb=progress_cb, timeout=20.0)
                head = dest.read_text(encoding="utf-8", errors="ignore")[:512]
                if "<device" not in head:
                    dest.unlink(missing_ok=True)
                    raise ValueError("下载内容非合法 CMSIS-SVD XML 文件")
                if log_cb:
                    log_cb(f"SVD 保存成功：{dest}")
                return dest
            except Exception as exc:
                last_err = exc
                if log_cb:
                    log_cb(f"当前源失败，尝试备用源：{exc}")

    raise RuntimeError(f"下载 {chip_model} SVD 失败：{last_err}")


def download_keil_pack(
    pack_family: str,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> Path:
    """仅下载指定的 Keil .pack 离线包到 `<install_root>/packs/` 并校验 ZIP 完整性。"""
    info = KEIL_PACK_REPOS.get(pack_family)
    if not info:
        raise ValueError(f"不支持的 Pack 名称：{pack_family}")

    tag = ""
    asset_name = ""
    download_url = ""
    repo = info.get("repo", "")
    if repo:
        try:
            if log_cb:
                log_cb(f"正在查询 GitHub Pack 仓库 {repo} ...")
            tag, asset_name, download_url = resolve_github_release_asset(repo, ".pack", proxy_url=proxy_url)
        except Exception as exc:
            if log_cb:
                log_cb(f"GitHub API 查询失败（{exc}），自动切换稳定版直链兜底...")

    if not download_url:
        fallback_url = info.get("fallback_url", "")
        if not fallback_url:
            raise RuntimeError(f"未能找到 {pack_family} 的可用下载链接")
        download_url = fallback_url
        asset_name = Path(fallback_url).name
        tag = "stable-fallback"

    packs_cache = Path(install_root) / "packs"
    pack_path = packs_cache / asset_name
    if log_cb:
        log_cb(f"准备下载 {tag} ({asset_name})...")
    download_file_with_fallback(
        url=download_url,
        dest_path=pack_path,
        proxy_url=proxy_url,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    if not zipfile.is_zipfile(pack_path):
        pack_path.unlink(missing_ok=True)
        raise ValueError(f"下载的 {asset_name} 不是有效的 CMSIS .pack (ZIP) 归档文件")

    if log_cb:
        log_cb(f".pack 下载并校验完成：{pack_path} ({pack_path.stat().st_size / 1048576:.2f} MB)")
    return pack_path


def install_keil_pack_to_keil(
    pack_path: Path | str,
    keil_install: Optional[KeilInstallation] = None,
    cpackget_exe: str = "",
    rte_path: str = "",
    log_cb: Optional[LogCallback] = None,
) -> str:
    """将本地 .pack 安装并配置到指定的 Keil MDK-ARM 实例（自动绑定其真实 RTEPATH / CMSIS_PACK_ROOT）。"""
    pack = Path(pack_path)
    if not pack.is_file():
        raise FileNotFoundError(f"未找到离线包文件：{pack}")

    if keil_install is not None:
        if not keil_install.supports_arm_pack:
            raise ValueError(
                f"所选 Keil 实例为 {keil_install.product_type} ({keil_install.root_dir})，"
                "不支持安装 ARM CMSIS .pack，请选择 MDK-ARM 实例。"
            )
        cpackget_exe = cpackget_exe or keil_install.cpackget_exe
        rte_path = rte_path or keil_install.rte_path

    env = os.environ.copy()
    if rte_path:
        Path(rte_path).mkdir(parents=True, exist_ok=True)
        env["CMSIS_PACK_ROOT"] = rte_path

    if cpackget_exe and Path(cpackget_exe).is_file():
        if log_cb:
            log_cb(f"调用 cpackget.exe 安装到 {rte_path or '默认 Packs 目录'}：{pack.name} ...")
        cmd = [cpackget_exe, "add", "--agree-embedded-license", str(pack)]
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180.0,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode != 0:
            raise RuntimeError(f"cpackget 安装失败（退出码 {proc.returncode}）：{output}")
        if log_cb:
            log_cb(f"Keil Pack 已配置完成：{pack.name} -> {rte_path or '默认 Packs 目录'}")
        return output or f"已安装到 {rte_path or '默认 Packs 目录'}"

    if keil_install is not None and keil_install.pack_unzip_exe and Path(keil_install.pack_unzip_exe).is_file():
        if log_cb:
            log_cb(f"未见 cpackget.exe，调用 Keil PackUnzip.exe 安装：{pack.name} ...")
        proc = subprocess.run(
            [keil_install.pack_unzip_exe, str(pack)],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180.0,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode != 0:
            raise RuntimeError(f"PackUnzip 安装失败（退出码 {proc.returncode}）：{output}")
        return output or "已通过 PackUnzip 完成安装"

    msg = f"未检测到可用 cpackget.exe / PackUnzip.exe，已保留离线包于 {pack}，请双击该文件或通过 Keil Pack Installer 导入。"
    if log_cb:
        log_cb(msg)
    return msg


def download_and_install_keil_pack(
    pack_family: str,
    install_root: Path | str,
    cpackget_exe: str = "",
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    install_to_keil: bool = True,
    keil_install: Optional[KeilInstallation] = None,
) -> tuple[Path, str]:
    """下载 Keil .pack 并按需配置安装到指定 Keil MDK-ARM 实例。"""
    pack_path = download_keil_pack(
        pack_family=pack_family,
        install_root=install_root,
        proxy_url=proxy_url,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )
    if not install_to_keil:
        msg = f"仅下载模式：已保存离线包至 {pack_path}（未配置到 Keil）。"
        if log_cb:
            log_cb(msg)
        return pack_path, msg

    install_msg = install_keil_pack_to_keil(
        pack_path=pack_path,
        keil_install=keil_install,
        cpackget_exe=cpackget_exe,
        log_cb=log_cb,
    )
    return pack_path, install_msg
