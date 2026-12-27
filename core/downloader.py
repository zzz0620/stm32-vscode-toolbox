"""工具链下载解压、User PATH 安全前置、独立 SVD 芯片库与 Keil Pack 离线安装模块。

安全约束：
1. 安装根目录由用户选择，默认取第一个非系统固定盘的 ``X:\\Tools``（见 core.paths）。
2. 可执行文件压缩包一律做 SHA256 校验：GitHub 最新版取 Release API 的 ``digest`` 字段，
   兜底直链使用本文件钉死的哈希；拿不到哈希时只走官方源，绝不经过第三方加速镜像。
3. PATH 更新仅限当前用户 User PATH：先快照备份（含注册表值类型），绝不删除已有条目，绝不触碰 Machine PATH。
4. 新版本解压校验通过后才替换旧版本，任何一步失败都保留原有安装。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.backup import BackupManager
from core.env_scanner import KeilInstallation
from core.proc import CancelToken, TaskCancelled, check_cancel, run_process
from core.winenv import read_user_path, write_user_path

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]
UserPathReader = Callable[[], tuple[str, int]]
UserPathWriter = Callable[[str, int], None]

USER_AGENT = "STM32-VSCode-Toolbox"
# Windows 自带「编辑环境变量」对话框只能编辑 2047 字符以内的值，部分旧安装程序也会在此处截断
USER_PATH_SAFE_LIMIT = 2047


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
    sha256: str = ""  # 对应 url（若有）或 fallback_url 的 SHA256
    description: str = ""


@dataclass(frozen=True)
class ReleaseAsset:
    tag: str
    name: str
    url: str
    sha256: str = ""


# 国内无代理直连 GitHub Releases 加速镜像前缀（仅在已知 SHA256 时才允许使用）
GITHUB_DOWNLOAD_MIRRORS: list[str] = [
    "https://gh-proxy.com/{url}",
    "https://ghfast.top/{url}",
]

TOOLCHAIN_CATALOG: list[ToolDownloadSpec] = [
    ToolDownloadSpec(
        key="openocd",
        display_name="xPack OpenOCD",
        version="0.12.0-7 / latest",
        url="",
        target_subdir="openocd",
        expected_exe="openocd.exe",
        github_repo="xpack-dev-tools/openocd-xpack",
        asset_keyword="win32-x64.zip",
        fallback_url="https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v0.12.0-7/xpack-openocd-0.12.0-7-win32-x64.zip",
        sha256="6bfd3c97135aafef8affc9af1acf34fd0e2b9ca26044506f6abd7f95b7630052",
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
        sha256="23412a240756a162e7b98a282f36aa2a23a88db5ce16a0cbc4fef7253768c810",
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
        sha256="07fc8261b42b20e71d1720b39068c2e14ffcee6396b76fb7a795fb460b78dc65",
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
        sha256="bfe6eadb245dc8213e0d3feea316b520cb2aae92f5667ffd76059ba6b05c430c",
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
        sha256="836ebe51fd71b6542dd7884c8fb2011192464b16c28e4b38fddc9350daba5ee8",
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
        sha256="74b6834e516bda9d061e1745d8e0b937caba46759a28826472e5df3f6030980a",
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

# Arm 官方 Open-CMSIS-Pack & ARM-software 镜像库（共 27 项，全部实测核实 .pack 资产，兜底直链均钉死 SHA256）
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
        "fallback_sha256": "42a2358e0cb7344a9a54ee14c95eb17af20ccbe44bd2b0a08b24fefbfb67b8c8",
        "desc": "STM32H7 高性能（H743/H750/H723 等）",
    },
    "STM32H7RSxx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32H7RSxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32H7RSxx_DFP/releases/download/v1.1.0/Keil.STM32H7RSxx_DFP.1.1.0.pack",
        "fallback_sha256": "e17f5f707c1d13ad6483aa2bd341bbfb9b273abae7317cd2eac4bbaa4cef6fb3",
        "desc": "STM32H7R/S 引导型高性能（H7R3/H7S7 等）",
    },
    "STM32H5xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32H5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32H5xx_DFP/releases/download/v2.3.1/Keil.STM32H5xx_DFP.2.3.1.pack",
        "fallback_sha256": "906b2f8802845ed21c4bc31512a816065991bd9839f1441d0126a667a50347b1",
        "desc": "STM32H5 Cortex-M33 高性能（H563/H503 等）",
    },
    "STM32F4xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F4xx_DFP/releases/download/v3.1.1/Keil.STM32F4xx_DFP.3.1.1.pack",
        "fallback_sha256": "cd6983099df1aaa7c482d24dd061827ccb44d6303f84a09bfebcdda9f98d4999",
        "desc": "STM32F4 经典主力（F407/F429/F405/F411 等）",
    },
    "STM32F1xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "",
        "fallback_url": "https://www.keil.com/pack/Keil.STM32F1xx_DFP.2.4.1.pack",
        "fallback_sha256": "807ea15da5b172b916bbc47b2b87f1e621240ad208d38e82a417a2ef8191e9d1",
        "desc": "STM32F1 经典入门（F103C8/RB/ZE 等）",
    },
    "STM32G4xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32G4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32G4xx_DFP/releases/download/v2.2.0/Keil.STM32G4xx_DFP.2.2.0.pack",
        "fallback_sha256": "092a8700e79d65fd0d7ffe50e6140ce71e3162cecc0cbcf14db5714a086fcc00",
        "desc": "STM32G4 混合信号与电控（G431/G474 等）",
    },
    "STM32F7xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F7xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F7xx_DFP/releases/download/v3.1.1/Keil.STM32F7xx_DFP.3.1.1.pack",
        "fallback_sha256": "0eddf78cffa96d07924eabbfe4b4aac45d58bc85376354163e98146c574cf0e5",
        "desc": "STM32F7 Cortex-M7（F746/F767 等）",
    },
    "STM32G0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32G0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32G0xx_DFP/releases/download/v2.1.0/Keil.STM32G0xx_DFP.2.1.0.pack",
        "fallback_sha256": "391e486cf4a69981bf1c10273e5b118b752b072af7557c9f4f9bd4e4302e91ed",
        "desc": "STM32G0 高性价比 M0+（G030/G070/G0B1 等）",
    },
    "STM32F0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F0xx_DFP/releases/download/v3.1.1/Keil.STM32F0xx_DFP.3.1.1.pack",
        "fallback_sha256": "b64035f71e80280d3e6b0f2677471d6f9701f482a1191b1f5c1ec4f2e5fc9e45",
        "desc": "STM32F0 入门级 M0（F030/F072 等）",
    },
    "STM32F2xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F2xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F2xx_DFP/releases/download/v3.1.0/Keil.STM32F2xx_DFP.3.1.0.pack",
        "fallback_sha256": "0c36d60606fd52d559d7527ac780c9021014ab50c69418ec810a40ed2d7b6ae5",
        "desc": "STM32F2 Cortex-M3（F205/F207 等）",
    },
    "STM32F3xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32F3xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32F3xx_DFP/releases/download/v3.1.0/Keil.STM32F3xx_DFP.3.1.0.pack",
        "fallback_sha256": "bfd67f2c27b1fff733f949fd977f1e540fa44113a84a70ce81ede3aef1cf60ba",
        "desc": "STM32F3 模拟混合信号（F303/F334 等）",
    },
    "STM32C0xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32C0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32C0xx_DFP/releases/download/v2.4.0/Keil.STM32C0xx_DFP.2.4.0.pack",
        "fallback_sha256": "423fab051a0f3eb96cc38ebac41b5e828ec27b2258e910b8b53772b99ddc5d2a",
        "desc": "STM32C0 8位替代低成本 M0+（C011/C031 等）",
    },
    "STM32N6xx_DFP": {
        "category": "STM32 主流与高性能",
        "repo": "Open-CMSIS-Pack/STM32N6xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32N6xx_DFP/releases/download/v1.2.2/Keil.STM32N6xx_DFP.1.2.2.pack",
        "fallback_sha256": "4fa5a18e8d9971e13ad07cd907f1c558a18e844df657f6fe6e6016485ada4710",
        "desc": "STM32N6 边缘 AI NPU 旗舰（Cortex-M55）",
    },
    # --- STM32 超低功耗与无线 ---
    "STM32L4xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L4xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L4xx_DFP/releases/download/v3.1.0/Keil.STM32L4xx_DFP.3.1.0.pack",
        "fallback_sha256": "03e4eaaeccb4597b3dbad8e77be5cf587e44fab24e7411f1b7298af2f22e7efc",
        "desc": "STM32L4 超低功耗主力（L431/L476/L4R5 等）",
    },
    "STM32L0xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L0xx_DFP/releases/download/v3.1.0/Keil.STM32L0xx_DFP.3.1.0.pack",
        "fallback_sha256": "d37d11f80098a6f8c24486a12eade9f0632261f53ba54b6fd1e51ce647f6bdf1",
        "desc": "STM32L0 超低功耗 M0+（L051/L073 等）",
    },
    "STM32L1xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L1xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L1xx_DFP/releases/download/v2.1.0/Keil.STM32L1xx_DFP.2.1.0.pack",
        "fallback_sha256": "ea6884e28d6ce9cf1401ba32349d0a0f44c5e5636812b7923281595277c721f8",
        "desc": "STM32L1 超低功耗 M3（L151/L152 等）",
    },
    "STM32L5xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32L5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32L5xx_DFP/releases/download/v2.1.0/Keil.STM32L5xx_DFP.2.1.0.pack",
        "fallback_sha256": "190ebdd8615107f9be69cd7a8bd9710e4c4240ed69c5886a5d7694a6d8c74c31",
        "desc": "STM32L5 TrustZone 超低功耗 M33",
    },
    "STM32U0xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32U0xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32U0xx_DFP/releases/download/v2.2.0/Keil.STM32U0xx_DFP.2.2.0.pack",
        "fallback_sha256": "50db8e7b7db463362cbad59c326b161903ab1d7effa9a127fc2277179286dfd1",
        "desc": "STM32U0 新一代超低功耗 M0+",
    },
    "STM32U5xx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32U5xx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32U5xx_DFP/releases/download/v3.2.0/Keil.STM32U5xx_DFP.3.2.0.pack",
        "fallback_sha256": "e320687fe534f2fe6902e9bcdee981315abea26c4ca547142af9b9439e958be6",
        "desc": "STM32U5 高集成超低功耗 M33（U575/U585 等）",
    },
    "STM32WBxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WBxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WBxx_DFP/releases/download/v2.0.1/Keil.STM32WBxx_DFP.2.0.1.pack",
        "fallback_sha256": "99ad2af644bdf1e4afd89100da2026612953603ec0600d5db1ed020ced54a5fb",
        "desc": "STM32WB 双核 BLE/Zigbee 无线（WB55 等）",
    },
    "STM32WBAxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WBAxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WBAxx_DFP/releases/download/v2.2.0/Keil.STM32WBAxx_DFP.2.2.0.pack",
        "fallback_sha256": "629532e024093307f0a46e47abbf1fe7826923720d9ad108684b0955316ea51a",
        "desc": "STM32WBA 新一代 BLE 5.4 无线 M33",
    },
    "STM32WLxx_DFP": {
        "category": "STM32 超低功耗与无线",
        "repo": "Open-CMSIS-Pack/STM32WLxx_DFP",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/STM32WLxx_DFP/releases/download/v2.1.0/Keil.STM32WLxx_DFP.2.1.0.pack",
        "fallback_sha256": "c86d1e9f262179e5aa163688fc82f6fec05f85a75cc9402ff4bd75a649eaab08",
        "desc": "STM32WL Sub-GHz LoRa 无线 SoC",
    },
    # --- ARM CMSIS 核心与组件 ---
    "ARM.CMSIS (v6)": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS_6",
        "fallback_url": "https://github.com/ARM-software/CMSIS_6/releases/download/v6.4.0/ARM.CMSIS.6.4.0.pack",
        "fallback_sha256": "b43f0dc22e9141a3f78f5cfb87249e7664404b54fc1275fec9f84a836a4bfdb9",
        "desc": "ARM CMSIS 6 核心包（新版 STM32 DFP 必需基础依赖）",
    },
    "ARM.CMSIS-DSP": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-DSP",
        "fallback_url": "https://github.com/ARM-software/CMSIS-DSP/releases/download/v1.18.0/ARM.CMSIS-DSP.1.18.0.pack",
        "fallback_sha256": "ab4dc7a3b1c734f755d3fb85c246ac6bf800a3faba62f049769bef5251035ed8",
        "desc": "ARM CMSIS-DSP 数字信号处理与矩阵运算库（FFT/PID/KF）",
    },
    "ARM.CMSIS-FreeRTOS": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-FreeRTOS",
        "fallback_url": "https://github.com/ARM-software/CMSIS-FreeRTOS/releases/download/v11.3.3/ARM.CMSIS-FreeRTOS.11.3.3.pack",
        "fallback_sha256": "edba5e0d13aa3bd2550a739d90fa9ddfe15128c05a98b45545f95466c6a58d7b",
        "desc": "ARM CMSIS-FreeRTOS 官方 Pack（RTOS2 适配）",
    },
    "ARM.CMSIS-Compiler": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "ARM-software/CMSIS-Compiler",
        "fallback_url": "https://github.com/ARM-software/CMSIS-Compiler/releases/download/v2.3.0/ARM.CMSIS-Compiler.2.3.0.pack",
        "fallback_sha256": "09b63a2f75b4d972cadbcaa9f0b3d09941c40a5fc069b25134c3009ed4c97385",
        "desc": "ARM CMSIS-Compiler 标准 I/O 重定向组件",
    },
    "ARM.CMSIS-Driver_STM32": {
        "category": "ARM CMSIS 核心与组件",
        "repo": "Open-CMSIS-Pack/CMSIS-Driver_STM32",
        "fallback_url": "https://github.com/Open-CMSIS-Pack/CMSIS-Driver_STM32/releases/download/v1.5.0/ARM.CMSIS-Driver_STM32.1.5.0.pack",
        "fallback_sha256": "0e2cbc442a6d8207dce237a6603322b02eeb49f069b73afc7ddb014fbf0487f5",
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
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_digest(raw: object) -> str:
    s = str(raw or "").strip().lower()
    if s.startswith("sha256:"):
        s = s.split(":", 1)[1]
    return s if re.fullmatch(r"[0-9a-f]{64}", s) else ""


def resolve_github_release_asset(repo: str, asset_keyword: str, proxy_url: str = "") -> ReleaseAsset:
    """查询 GitHub Latest Release，返回匹配资产（含 API 提供的 SHA256 digest）。"""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    data = _http_get_json(api_url, proxy_url=proxy_url)
    tag = str(data.get("tag_name") or "")
    kw_low = asset_keyword.lower()
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        low = name.lower()
        if kw_low in low and not low.endswith((".sha256", ".sha", ".asc", ".sig")):
            return ReleaseAsset(
                tag=tag,
                name=name,
                url=str(asset.get("browser_download_url") or ""),
                sha256=_parse_digest(asset.get("digest")),
            )
    raise RuntimeError(f"在 {repo} ({tag}) 中未找到匹配 '{asset_keyword}' 的资产文件")


def download_file(
    url: str,
    dest_path: Path | str,
    proxy_url: str = "",
    expected_sha256: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    timeout: float = 30.0,
    cancel: Optional[CancelToken] = None,
) -> Path:
    """带进度回调、可取消与可选 SHA256 校验的下载（临时文件落盘后原子重命名）。"""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    opener = build_opener(proxy_url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    hasher = hashlib.sha256()
    downloaded = 0
    start_ts = time.monotonic()
    last_emit = 0.0

    try:
        with opener.open(req, timeout=timeout) as resp, tmp.open("wb") as fp:
            total = int(resp.headers.get("Content-Length") or 0)
            while True:
                check_cancel(cancel)
                chunk = resp.read(65536)
                if not chunk:
                    break
                fp.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if progress_cb and (now - last_emit >= 0.1 or (total and downloaded >= total)):
                    last_emit = now
                    elapsed = max(now - start_ts, 0.001)
                    speed_kb = downloaded / 1024.0 / elapsed
                    speed_str = f"{speed_kb / 1024.0:.2f} MB/s" if speed_kb >= 1024 else f"{speed_kb:.0f} KB/s"
                    progress_cb(downloaded, total, speed_str)
        if total and downloaded != total:
            raise IOError(f"下载不完整：{downloaded}/{total} 字节")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

    if expected_sha256:
        actual = hasher.hexdigest().lower()
        if actual != expected_sha256.lower():
            tmp.unlink(missing_ok=True)
            raise ValueError(f"SHA256 校验失败：期望 {expected_sha256}，实际 {actual}")

    os.replace(tmp, dest)
    return dest


def expand_download_candidates(url: str, proxy_url: str = "", expected_sha256: str = "") -> list[str]:
    """生成多源候选下载列表。

    只有在已知 SHA256 时才加入第三方加速镜像（镜像内容可被校验）；否则只走官方源，
    防止镜像被篡改后把恶意可执行文件放进 PATH。
    """
    is_github = url.startswith("https://github.com/") or url.startswith("https://raw.githubusercontent.com/")
    if not is_github or not expected_sha256:
        return [url]
    mirrored = [m.format(url=url) for m in GITHUB_DOWNLOAD_MIRRORS]
    if proxy_url and proxy_url.strip():
        return [url, *mirrored]
    return [*mirrored, url]


def download_file_with_fallback(
    url: str,
    dest_path: Path | str,
    proxy_url: str = "",
    expected_sha256: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    timeout: float = 25.0,
    cancel: Optional[CancelToken] = None,
) -> Path:
    """支持多源自动回退的下载（有代理走官方优先，无代理走已校验镜像优先）。"""
    candidates = expand_download_candidates(url, proxy_url=proxy_url, expected_sha256=expected_sha256)
    if not expected_sha256 and log_cb:
        log_cb("[安全] 未获得该文件的 SHA256，只从官方源下载，不使用第三方加速镜像。")
    last_err: Optional[Exception] = None
    for idx, cand_url in enumerate(candidates):
        check_cancel(cancel)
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
                cancel=cancel,
            )
        except TaskCancelled:
            raise
        except Exception as exc:
            last_err = exc
            if log_cb:
                log_cb(f"当前下载源不可用（{exc}），尝试下一候选源...")
    raise RuntimeError(f"所有下载源均失败：{last_err}")


def sha256_of_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_extract_zip(zip_path: Path, extract_dir: Path, cancel: Optional[CancelToken] = None) -> None:
    """防 Zip-Slip 路径穿越的安全解压（拒绝绝对路径、盘符与 .. 越界成员）。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = zf.infolist()
        for member in members:
            name = member.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"压缩包含绝对路径成员，拒绝解压：{member.filename}")
            target = (extract_dir / name).resolve()
            try:
                target.relative_to(root_resolved)
            except ValueError:
                raise ValueError(f"压缩包含越界路径成员，拒绝解压：{member.filename}") from None
        for member in members:
            check_cancel(cancel)
            zf.extract(member, extract_dir)


def _locate_executable(search_root: Path, expected_exe: str) -> Optional[Path]:
    """解压后定位目标可执行文件（优先 bin 目录、路径最短者）。"""
    low = expected_exe.lower()
    hits = [p for p in search_root.rglob(expected_exe) if p.is_file() and p.name.lower() == low]
    if not hits:
        return None
    hits.sort(key=lambda p: (0 if p.parent.name.lower() == "bin" else 1, len(p.parts)))
    return hits[0].resolve()


def _resolve_tool_download(
    spec: ToolDownloadSpec,
    proxy_url: str,
    log_cb: Optional[LogCallback],
) -> tuple[str, str, str]:
    """返回 (url, 文件名, sha256)。"""
    if spec.url:
        return spec.url, Path(spec.url).name, spec.sha256
    if spec.github_repo:
        try:
            if log_cb:
                log_cb(f"正在查询 {spec.github_repo} 最新 Release...")
            asset = resolve_github_release_asset(spec.github_repo, spec.asset_keyword, proxy_url=proxy_url)
            sha = asset.sha256
            if not sha and spec.fallback_url and Path(spec.fallback_url).name == asset.name:
                sha = spec.sha256
            if log_cb:
                log_cb(f"匹配到版本 {asset.tag}：{asset.name}" + ("（已获取 SHA256）" if sha else "（Release 未提供 SHA256）"))
            return asset.url, asset.name, sha
        except Exception as exc:
            if not spec.fallback_url:
                raise
            if log_cb:
                log_cb(f"GitHub API 查询失败（{exc}），自动切换已校验的稳定版直链：{Path(spec.fallback_url).name}")
    if not spec.fallback_url:
        raise RuntimeError(f"{spec.display_name} 未配置下载地址")
    return spec.fallback_url, Path(spec.fallback_url).name, spec.sha256


def download_and_install_tool(
    spec: ToolDownloadSpec,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    cancel: Optional[CancelToken] = None,
) -> Path:
    """下载、校验并解压工具到 ``<install_root>/<subdir>``，返回可执行文件所在目录。

    新版本在临时目录解压并确认可执行文件存在后才替换旧版本；替换失败自动恢复旧版本。
    """
    root = Path(install_root)
    cache_dir = root / "_downloads"
    target_dir = root / spec.target_subdir
    cache_dir.mkdir(parents=True, exist_ok=True)

    url, filename, sha = _resolve_tool_download(spec, proxy_url, log_cb)
    archive_path = cache_dir / (filename or f"{spec.key}.zip")

    if archive_path.is_file() and sha and sha256_of_file(archive_path) == sha:
        if log_cb:
            log_cb(f"已存在校验通过的缓存包，跳过下载：{archive_path.name}")
    else:
        if log_cb:
            log_cb(f"开始下载 {spec.display_name}（{'代理' if proxy_url else '直连/镜像'}）：{url}")
        download_file_with_fallback(
            url=url,
            dest_path=archive_path,
            proxy_url=proxy_url,
            expected_sha256=sha,
            progress_cb=progress_cb,
            log_cb=log_cb,
            cancel=cancel,
        )

    check_cancel(cancel)
    if log_cb:
        log_cb(f"下载完成，正在解压到临时目录并校验 {spec.expected_exe} ...")
    tmp_extract = root / f"_extract_{spec.key}_{os.getpid()}"
    old_backup = root / f"_old_{spec.key}_{os.getpid()}"
    shutil.rmtree(tmp_extract, ignore_errors=True)
    try:
        _safe_extract_zip(archive_path, tmp_extract, cancel=cancel)
        children = list(tmp_extract.iterdir())
        src_root = children[0] if (len(children) == 1 and children[0].is_dir()) else tmp_extract
        if _locate_executable(src_root, spec.expected_exe) is None:
            raise FileNotFoundError(f"压缩包中未找到 {spec.expected_exe}，已保留原有安装不做替换")

        check_cancel(cancel)
        moved_old = False
        if target_dir.exists():
            shutil.rmtree(old_backup, ignore_errors=True)
            try:
                # 只用重命名（同盘瞬间完成）；绝不退化为「复制再删除」，否则被占用的文件会让旧安装只剩一半
                os.rename(target_dir, old_backup)
            except OSError as exc:
                raise RuntimeError(
                    f"无法替换 {target_dir}：其中有文件正在被使用（{exc}）。"
                    "请先关闭 VS Code、OpenOCD 等可能占用该工具的程序后重试，原有安装未做任何改动。"
                ) from None
            moved_old = True
        try:
            os.rename(src_root, target_dir)
        except BaseException:
            if moved_old and old_backup.exists() and not target_dir.exists():
                os.rename(old_backup, target_dir)
            raise
        exe_path = _locate_executable(target_dir, spec.expected_exe)
        if exe_path is None:
            shutil.rmtree(target_dir, ignore_errors=True)
            if moved_old and old_backup.exists():
                shutil.move(str(old_backup), str(target_dir))
            raise FileNotFoundError(f"安装后未找到 {spec.expected_exe}，已恢复原有安装")
        if moved_old:
            shutil.rmtree(old_backup, ignore_errors=True)
    finally:
        shutil.rmtree(tmp_extract, ignore_errors=True)

    if log_cb:
        log_cb(f"安装成功：{exe_path}")
    return exe_path.parent


def _norm_path_key(item: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.expandvars(item.strip().strip('"')))).rstrip("\\/")


def build_prepended_user_path(current_user_path: str, prepend_dirs: list[str]) -> str:
    """把指定目录前置到 User PATH，自动去重并保留全部已有条目的原始写法（含 %VAR%）。"""
    existing = [p.strip() for p in current_user_path.split(";") if p.strip()]
    new_list: list[str] = []
    seen: set[str] = set()

    for d in prepend_dirs:
        cleaned = str(Path(d)).rstrip("\\/")
        if not cleaned:
            continue
        key = _norm_path_key(cleaned)
        if key not in seen:
            seen.add(key)
            new_list.append(cleaned)

    for item in existing:
        key = _norm_path_key(item)
        if key not in seen:
            seen.add(key)
            new_list.append(item)

    return ";".join(new_list)


def refresh_process_path(prepend_dirs: list[str]) -> None:
    """把新目录前置到当前进程 PATH（仅影响工具箱自身之后启动的子进程）。"""
    os.environ["PATH"] = build_prepended_user_path(os.environ.get("PATH", ""), prepend_dirs)


def prepend_dirs_to_user_path(
    prepend_dirs: list[str],
    backup_mgr: BackupManager,
    current_path_reader: UserPathReader = read_user_path,
    user_path_writer: UserPathWriter = write_user_path,
) -> tuple[str, str]:
    """备份后将指定目录前置写入当前用户 User PATH，返回 (snapshot_id, new_user_path)。"""
    valid_dirs = [str(Path(d)) for d in prepend_dirs if str(d).strip()]
    if not valid_dirs:
        raise ValueError("未提供需要前置写入的目录")

    old_path, value_type = current_path_reader()
    new_path = build_prepended_user_path(old_path, valid_dirs)
    if new_path == old_path:
        raise ValueError("这些目录已经位于 User PATH 最前面，无需重复写入。")
    if len(new_path) > USER_PATH_SAFE_LIMIT:
        raise ValueError(
            f"写入后 User PATH 将达到 {len(new_path)} 字符，超过 {USER_PATH_SAFE_LIMIT} 字符"
            "（Windows「编辑环境变量」对话框与部分安装程序在此处会截断 PATH）。"
            "请先清理无效的 User PATH 条目，或改为在「VS Code 设置」页给 VS Code 配置工具绝对路径。"
        )
    snap = backup_mgr.backup_user_path(
        old_path,
        value_type=value_type,
        tag="user_path_prepend",
        description=f"前置写入 User PATH: {', '.join(valid_dirs)}",
    )
    user_path_writer(new_path, value_type)
    return snap.snapshot_id, new_path


def download_svd_file(
    chip_model: str,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    cancel: Optional[CancelToken] = None,
) -> Path:
    """从开源 cmsis-svd-data 拉取独立 .svd 并保存到 ``<install_root>/svd/``（解析 XML 校验内容）。"""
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
    if proxy_url:
        official = "https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/{rel_path}"
        mirrors = [official, *[m for m in SVD_RAW_MIRRORS if m != official]]
    else:
        mirrors = list(SVD_RAW_MIRRORS)

    last_err: Optional[Exception] = None
    for filename, rel_path in candidate_rel_paths:
        dest = svd_dir / filename
        tmp_dest = svd_dir / f".{filename}.download"
        for tmpl in mirrors:
            check_cancel(cancel)
            url = tmpl.format(rel_path=rel_path)
            try:
                if log_cb:
                    log_cb(f"正在拉取 SVD：{url}")
                download_file(url=url, dest_path=tmp_dest, proxy_url=proxy_url, progress_cb=progress_cb, timeout=20.0, cancel=cancel)
                try:
                    root = ET.parse(tmp_dest).getroot()
                except ET.ParseError as exc:
                    raise ValueError(f"下载内容不是合法 XML：{exc}") from None
                if root.tag.split("}")[-1].lower() != "device" or root.find("peripherals") is None:
                    raise ValueError("下载内容不是 CMSIS-SVD 设备描述文件")
                os.replace(tmp_dest, dest)
                if log_cb:
                    log_cb(f"SVD 保存成功：{dest}")
                return dest
            except TaskCancelled:
                tmp_dest.unlink(missing_ok=True)
                raise
            except Exception as exc:
                tmp_dest.unlink(missing_ok=True)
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
    cancel: Optional[CancelToken] = None,
) -> Path:
    """仅下载指定的 Keil .pack 离线包到 ``<install_root>/packs/`` 并校验哈希与 ZIP 完整性。"""
    info = KEIL_PACK_REPOS.get(pack_family)
    if not info:
        raise ValueError(f"不支持的 Pack 名称：{pack_family}")

    asset: Optional[ReleaseAsset] = None
    repo = info.get("repo", "")
    if repo:
        try:
            if log_cb:
                log_cb(f"正在查询 GitHub Pack 仓库 {repo} ...")
            asset = resolve_github_release_asset(repo, ".pack", proxy_url=proxy_url)
        except Exception as exc:
            if log_cb:
                log_cb(f"GitHub API 查询失败（{exc}），自动切换已校验的稳定版直链...")

    if asset is None:
        fallback_url = info.get("fallback_url", "")
        if not fallback_url:
            raise RuntimeError(f"未能找到 {pack_family} 的可用下载链接")
        asset = ReleaseAsset("stable-fallback", Path(fallback_url).name, fallback_url, info.get("fallback_sha256", ""))
    elif not asset.sha256 and Path(info.get("fallback_url", "")).name == asset.name:
        asset = ReleaseAsset(asset.tag, asset.name, asset.url, info.get("fallback_sha256", ""))

    pack_path = Path(install_root) / "packs" / asset.name
    if log_cb:
        log_cb(f"准备下载 {asset.tag} ({asset.name})...")
    download_file_with_fallback(
        url=asset.url,
        dest_path=pack_path,
        proxy_url=proxy_url,
        expected_sha256=asset.sha256,
        progress_cb=progress_cb,
        log_cb=log_cb,
        cancel=cancel,
    )

    if not zipfile.is_zipfile(pack_path):
        pack_path.unlink(missing_ok=True)
        raise ValueError(f"下载的 {asset.name} 不是有效的 CMSIS .pack (ZIP) 归档文件")
    with zipfile.ZipFile(pack_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            pack_path.unlink(missing_ok=True)
            raise ValueError(f"{asset.name} 内部文件 {bad} 损坏")

    if log_cb:
        log_cb(f".pack 下载并校验完成：{pack_path} ({pack_path.stat().st_size / 1048576:.2f} MB)")
    return pack_path


def install_keil_pack_to_keil(
    pack_path: Path | str,
    keil_install: Optional[KeilInstallation] = None,
    cpackget_exe: str = "",
    rte_path: str = "",
    log_cb: Optional[LogCallback] = None,
    cancel: Optional[CancelToken] = None,
) -> str:
    """将本地 .pack 安装到指定的 Keil MDK-ARM 实例（绑定其真实 RTEPATH / CMSIS_PACK_ROOT）。"""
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
        res = run_process([cpackget_exe, "add", "--agree-embedded-license", str(pack)], timeout=180.0, cancel=cancel, env=env)
        if res.returncode != 0:
            raise RuntimeError(f"cpackget 安装失败（退出码 {res.returncode}）：{res.combined}")
        if log_cb:
            log_cb(f"Keil Pack 已配置完成：{pack.name} -> {rte_path or '默认 Packs 目录'}")
        return res.combined or f"已安装到 {rte_path or '默认 Packs 目录'}"

    if keil_install is not None and keil_install.pack_unzip_exe and Path(keil_install.pack_unzip_exe).is_file():
        if log_cb:
            log_cb(f"未见 cpackget.exe，调用 Keil PackUnzip.exe 安装：{pack.name} ...")
        res = run_process([keil_install.pack_unzip_exe, str(pack)], timeout=180.0, cancel=cancel, env=env)
        if res.returncode != 0:
            raise RuntimeError(f"PackUnzip 安装失败（退出码 {res.returncode}）：{res.combined}")
        return res.combined or "已通过 PackUnzip 完成安装"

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
    install_to_keil: bool = False,
    keil_install: Optional[KeilInstallation] = None,
    cancel: Optional[CancelToken] = None,
) -> tuple[Path, str]:
    """下载 Keil .pack，并在 install_to_keil=True 时安装到指定 Keil MDK-ARM 实例。"""
    pack_path = download_keil_pack(
        pack_family=pack_family,
        install_root=install_root,
        proxy_url=proxy_url,
        progress_cb=progress_cb,
        log_cb=log_cb,
        cancel=cancel,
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
        cancel=cancel,
    )
    return pack_path, install_msg
