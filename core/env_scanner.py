"""本机环境、PATH 冲突、USB 下载器/串口扫描与 OpenOCD 硬件握手诊断模块。

安全约束：本模块所有系统查询均为只读操作，绝不修改注册表或系统级 Machine PATH。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import read_jsonc_file
from core.hpm_support import HpmSdkInstallation, detect_hpm_sdks

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ProxyConfig:
    enabled: bool = False
    server: str = ""
    source: str = "system_readonly"

    @property
    def url(self) -> str:
        if not self.enabled or not self.server:
            return ""
        s = self.server.strip()
        if "=" in s:
            # 处理如 "http=127.0.0.1:7890;https=127.0.0.1:7890"
            parts = dict(item.split("=", 1) for item in s.split(";") if "=" in item)
            s = parts.get("https") or parts.get("http") or next(iter(parts.values()), "")
        if s and "://" not in s:
            s = f"http://{s}"
        return s


@dataclass
class ToolCandidate:
    path: str
    source: str  # "User PATH" | "Machine PATH" | "Local Scan"
    version: str = ""
    active: bool = False
    status: str = "ok"  # "ok" | "warning" | "conflict"
    note: str = ""


@dataclass
class ToolCheckResult:
    name: str
    executable: str
    found: bool
    active_path: str = ""
    version: str = ""
    status: str = "missing"  # "ok" | "warning" | "conflict" | "missing"
    issues: list[str] = field(default_factory=list)
    candidates: list[ToolCandidate] = field(default_factory=list)


@dataclass
class VSCodePaths:
    found: bool
    code_cmd: str = ""
    install_dir: str = ""
    settings_json: str = ""
    keybindings_json: str = ""
    extensions_dir: str = ""


@dataclass
class KeilInstallation:
    product_type: str  # "MDK-ARM" | "C51" | "C251" | "C166"
    root_dir: str
    version: str = ""
    supports_arm_pack: bool = False
    rte_path: str = ""
    cpackget_exe: str = ""
    pack_unzip_exe: str = ""
    uv4_exe: str = ""
    source: str = "Local Scan"

    @property
    def display_label(self) -> str:
        ver = f" {self.version}" if self.version else ""
        if not self.supports_arm_pack:
            return f"[{self.product_type}{ver}] {self.root_dir}（不支持 ARM Pack）"
        tool_tag = "cpackget 就绪" if self.cpackget_exe else ("PackUnzip 可用" if self.pack_unzip_exe else "需手动导入")
        return f"[{self.product_type}{ver}] {self.root_dir}（{tool_tag}）"


@dataclass
class KeilInfo:
    found: bool
    mdk_root: str = ""
    cpackget_exe: str = ""
    packs_dir: str = ""
    note: str = ""
    installations: list[KeilInstallation] = field(default_factory=list)


@dataclass
class HardwareDevice:
    kind: str  # "CMSIS-DAP" | "ST-Link" | "J-Link" | "COM"
    name: str
    port: str = ""
    pnp_id: str = ""
    recommended_interface: str = ""


@dataclass
class HandshakeResult:
    status: str  # "CONNECTED" | "PROBE_ONLY" | "NO_PROBE" | "ERROR"
    summary: str
    detail: str
    command: str
    raw_output: str


@dataclass
class CubeMXInfo:
    found: bool
    exe_path: str = ""
    note: str = ""


@dataclass
class EnvironmentReport:
    vscode: VSCodePaths
    keil: KeilInfo
    proxy: ProxyConfig
    user_path_entries: list[str]
    machine_path_entries: list[str]
    tools: list[ToolCheckResult]
    probes: list[HardwareDevice]
    com_ports: list[HardwareDevice]
    cubemx: CubeMXInfo = field(default_factory=lambda: CubeMXInfo(found=False, note="未检测"))
    user_path_length: int = 0
    hpm_sdks: list[HpmSdkInstallation] = field(default_factory=list)


def _run_hidden(cmd: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    """静默执行子进程，不弹出控制台黑框。"""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"执行超时（>{timeout}s）"
    except OSError as exc:
        return -2, "", str(exc)


def detect_system_proxy() -> ProxyConfig:
    """只读检测 Windows Internet Settings 系统代理设置。"""
    if winreg is None:
        return ProxyConfig(enabled=False, server="", source="unsupported")
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            0,
            winreg.KEY_READ,
        ) as key:
            enabled = False
            server = ""
            try:
                val, _ = winreg.QueryValueEx(key, "ProxyEnable")
                enabled = bool(val)
            except FileNotFoundError:
                pass
            try:
                val, _ = winreg.QueryValueEx(key, "ProxyServer")
                server = str(val).strip()
            except FileNotFoundError:
                pass
            return ProxyConfig(enabled=enabled, server=server, source="system_readonly")
    except OSError:
        return ProxyConfig(enabled=False, server="", source="readonly_failed")


def _read_reg_path_readonly(hive: int, subkey: str) -> str:
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            return str(val)
    except OSError:
        return ""


def get_raw_user_path() -> str:
    """只读获取当前用户的原始 User PATH 字符串。"""
    if winreg is not None:
        return _read_reg_path_readonly(winreg.HKEY_CURRENT_USER, r"Environment")
    return os.environ.get("PATH", "")


def get_env_paths() -> tuple[list[str], list[str]]:
    """只读分别获取 User PATH 与 Machine PATH 条目列表。"""
    user_raw = get_raw_user_path()
    machine_raw = (
        _read_reg_path_readonly(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        )
        if winreg is not None
        else ""
    )

    def _split(raw: str) -> list[str]:
        items = []
        for entry in raw.split(";"):
            expanded = os.path.expandvars(entry.strip().strip('"'))
            if expanded:
                items.append(expanded)
        return items

    return _split(user_raw), _split(machine_raw)


def detect_vscode() -> VSCodePaths:
    """自动检测 VS Code 安装路径及用户配置文件路径。"""
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    user_profile = Path(os.environ.get("USERPROFILE", Path.home()))

    settings_json = appdata / "Code" / "User" / "settings.json"
    keybindings_json = appdata / "Code" / "User" / "keybindings.json"
    extensions_dir = user_profile / ".vscode" / "extensions"

    candidate_cmds = [
        Path(r"E:\Microsoft VS Code\bin\code.cmd"),
        local_appdata / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft VS Code" / "bin" / "code.cmd",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft VS Code" / "bin" / "code.cmd",
    ]

    user_paths, machine_paths = get_env_paths()
    for p in user_paths + machine_paths:
        candidate_cmds.append(Path(p) / "code.cmd")

    found_cmd = ""
    for cand in candidate_cmds:
        if cand.is_file():
            found_cmd = str(cand.resolve())
            break

    install_dir = str(Path(found_cmd).parent.parent) if found_cmd else ""
    return VSCodePaths(
        found=bool(found_cmd),
        code_cmd=found_cmd,
        install_dir=install_dir,
        settings_json=str(settings_json),
        keybindings_json=str(keybindings_json),
        extensions_dir=str(extensions_dir),
    )


def _parse_keil_tools_ini(ini_path: Path) -> dict[str, dict[str, str]]:
    """安全只读解析 Keil TOOLS.INI（跳过任何 LIC* 授权行，仅提取路径、版本与段结构）。"""
    sections: dict[str, dict[str, str]] = {}
    current = ""
    try:
        lines = ini_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return sections

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().upper()
            sections.setdefault(current, {})
            continue
        if "=" in line and current:
            k, v = line.split("=", 1)
            key_up = k.strip().upper()
            # 严格跳过授权密钥相关字段
            if key_up.startswith("LIC"):
                continue
            sections[current][key_up] = v.strip().strip('"')
    return sections


def inspect_keil_directory(root_dir: Path | str, source: str = "Manual") -> list[KeilInstallation]:
    """根据指定 Keil 根目录解析其包含的一个或多个 Keil 产品实例（MDK-ARM / C51 / C251 / C166）。"""
    root = Path(root_dir)
    if not root.is_dir():
        return []

    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    default_packs = str(local_appdata / "Arm" / "Packs")

    ini_path = root / "TOOLS.INI"
    sections = _parse_keil_tools_ini(ini_path) if ini_path.is_file() else {}
    uv2 = sections.get("UV2", {})
    rte_path = uv2.get("RTEPATH", "").strip()
    cmsis_toolbox = uv2.get("CMSIS_TOOLBOX", "").strip()

    uv4_path = root / "UV4" / "UV4.exe"
    pack_unzip_path = root / "UV4" / "PackUnzip.exe"
    uv4_str = str(uv4_path) if uv4_path.is_file() else ""
    pack_unzip_str = str(pack_unzip_path) if pack_unzip_path.is_file() else ""

    results: list[KeilInstallation] = []

    # 1. MDK-ARM
    has_arm_section = "ARM" in sections or "ARMADS" in sections
    has_arm_dir = (root / "ARM").is_dir()
    if has_arm_section or (has_arm_dir and (uv4_path.is_file() or (root / "ARM" / "cmsis-toolbox").is_dir())):
        arm_sec = sections.get("ARM") or sections.get("ARMADS") or {}
        ver = arm_sec.get("VERSION", "").lstrip("vV")
        cpackget_candidates = []
        if cmsis_toolbox:
            cpackget_candidates.append(Path(cmsis_toolbox) / "bin" / "cpackget.exe")
        cpackget_candidates.append(root / "ARM" / "cmsis-toolbox" / "bin" / "cpackget.exe")
        cpackget_str = next((str(p.resolve()) for p in cpackget_candidates if p.is_file()), "")
        actual_rte = rte_path or (
            str(root / "ARM" / "PACK") if (root / "ARM" / "PACK").is_dir() else default_packs
        )
        results.append(
            KeilInstallation(
                product_type="MDK-ARM",
                root_dir=str(root.resolve()),
                version=ver,
                supports_arm_pack=True,
                rte_path=actual_rte,
                cpackget_exe=cpackget_str,
                pack_unzip_exe=pack_unzip_str,
                uv4_exe=uv4_str,
                source=source,
            )
        )

    # 2. C51 / C251 / C166（须存在对应工具链子目录，避免 MDK TOOLS.INI 残留空节误报）
    for prod in ("C51", "C251", "C166"):
        if (root / prod).is_dir():
            ver = sections.get(prod, {}).get("VERSION", "").lstrip("vV")
            results.append(
                KeilInstallation(
                    product_type=prod,
                    root_dir=str(root.resolve()),
                    version=ver,
                    supports_arm_pack=False,
                    uv4_exe=uv4_str,
                    source=source,
                )
            )

    return results


def detect_keil_installations() -> list[KeilInstallation]:
    """通过只读注册表与常见磁盘路径探测本机全部 Keil 安装实例（区分 MDK-ARM / C51 / C251 / C166）。"""
    candidate_roots: list[tuple[Path, str]] = []

    # 1. 只读查询 Windows 注册表 Keil\Products 键
    if winreg is not None:
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\Keil\Products", r"SOFTWARE\WOW6432Node\Keil\Products"):
                try:
                    with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ) as k:
                        idx = 0
                        while True:
                            try:
                                prod_key = winreg.EnumKey(k, idx)
                                idx += 1
                                with winreg.OpenKey(k, prod_key, 0, winreg.KEY_READ) as sk:
                                    raw_path, _ = winreg.QueryValueEx(sk, "Path")
                                    p = Path(str(raw_path).strip().strip('"'))
                                    # 注册表 Path 通常指向 ...\MDK\ARM 或 ...\C251，根目录是其父目录
                                    root = p.parent if p.name.upper() in ("ARM", "C51", "C251", "C166") else p
                                    if root.is_dir():
                                        candidate_roots.append((root, "Registry"))
                            except OSError:
                                break
                except OSError:
                    continue

    # 2. 扫描常见盘符 Keil 目录（只查顶层固定子目录，毫秒级完成）
    sub_patterns = (
        "Keil_v5",
        r"Keil_v5\MDK",
        r"Keil_v5\C51",
        r"Keil_v5\C251",
        "Keil",
        r"Keil\MDK",
        "MDK",
        r"Software\Keil_v5",
        r"Software\Keil_v5\MDK",
    )
    for drive in ("C", "D", "E", "F", "G"):
        d_root = Path(f"{drive}:\\")
        if not d_root.exists():
            continue
        for rel in sub_patterns:
            cand = d_root / rel
            if (cand / "TOOLS.INI").is_file() or (cand / "UV4" / "UV4.exe").is_file():
                candidate_roots.append((cand, "Local Scan"))

    installations: list[KeilInstallation] = []
    seen: set[tuple[str, str]] = set()
    for root, src in candidate_roots:
        for inst in inspect_keil_directory(root, source=src):
            dedup_key = (os.path.normcase(inst.root_dir), inst.product_type)
            if dedup_key not in seen:
                seen.add(dedup_key)
                installations.append(inst)

    # MDK-ARM 排在最前面，且带 cpackget.exe 的优先
    installations.sort(
        key=lambda x: (
            0 if x.supports_arm_pack else 1,
            0 if x.cpackget_exe else 1,
            x.root_dir.lower(),
        )
    )
    return installations


def detect_keil() -> KeilInfo:
    """检测本机全部 Keil 实例并汇总主 MDK-ARM 信息（区分 C51/C251）。"""
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    default_packs = str(local_appdata / "Arm" / "Packs")
    installations = detect_keil_installations()

    mdk_list = [i for i in installations if i.supports_arm_pack]
    if mdk_list:
        primary = mdk_list[0]
        summary_parts = [f"{i.product_type} {i.version}".strip() + f" ({i.root_dir})" for i in installations]
        return KeilInfo(
            found=True,
            mdk_root=primary.root_dir,
            cpackget_exe=primary.cpackget_exe,
            packs_dir=primary.rte_path or default_packs,
            note=f"探测到 {len(installations)} 个 Keil 实例：" + " | ".join(summary_parts),
            installations=installations,
        )

    if installations:
        summary_parts = [f"{i.product_type} {i.version}".strip() + f" ({i.root_dir})" for i in installations]
        return KeilInfo(
            found=False,
            packs_dir=default_packs if Path(default_packs).is_dir() else "",
            note="仅检测到非 ARM Keil：" + " | ".join(summary_parts) + "（不支持 ARM CMSIS Pack）",
            installations=installations,
        )

    return KeilInfo(
        found=False,
        packs_dir=default_packs if Path(default_packs).is_dir() else "",
        note="未检测到 Keil MDK-ARM（不影响纯 VS Code + CMake 流程）",
        installations=[],
    )


def find_openocd_scripts_dir(openocd_exe: Path | str) -> Optional[Path]:
    """根据 openocd.exe 定位其对应的 scripts 目录。"""
    exe = Path(openocd_exe)
    base = exe.parent.parent  # 通常是 openocd 根目录
    candidates = [
        base / "openocd" / "scripts",
        base / "share" / "openocd" / "scripts",
        base / "scripts",
        exe.parent / "scripts",
    ]
    for c in candidates:
        if (c / "target").is_dir() or (c / "interface").is_dir():
            return c
    return None


def inspect_openocd_integrity(openocd_exe: Path | str) -> tuple[str, str]:
    """检查 OpenOCD 是否完整（区分先楫 HPM RISC-V 专用版与缺失 stm32h7x.cfg 的裁剪版）。"""
    exe = Path(openocd_exe).resolve()
    # 先识别是否为先楫 sdk_env 内置的 RISC-V OpenOCD
    for parent in (exe.parent.parent, exe.parent.parent.parent):
        if (parent / "hpm_sdk" / "boards" / "openocd").is_dir():
            return (
                "conflict",
                "先楫 HPM RISC-V 专用 OpenOCD（无 STM32 脚本；供 HPM6750 等先楫芯片使用，STM32 请用完整版 xPack 0.12）",
            )

    scripts_dir = find_openocd_scripts_dir(exe)
    if scripts_dir is None:
        return "conflict", "缺少 scripts 目录（疑似不完整或裁剪版 OpenOCD）"
    missing = []
    if not (scripts_dir / "target" / "stm32h7x.cfg").is_file():
        missing.append("stm32h7x.cfg")
    if not (scripts_dir / "interface" / "cmsis-dap.cfg").is_file():
        missing.append("cmsis-dap.cfg")
    if missing:
        return "conflict", f"裁剪版 OpenOCD：缺少 {', '.join(missing)}"
    return "ok", f"完整版（scripts: {scripts_dir}）"


def _probe_tool_version(tool_name: str, exe_path: str) -> str:
    flag = "--version"
    code, out, err = _run_hidden([exe_path, flag], timeout=4.0)
    combined = (out + "\n" + err).strip()
    if not combined:
        return "未知版本" if code == 0 else f"执行失败(code={code})"
    first_line = next((line.strip() for line in combined.splitlines() if line.strip()), "")
    if tool_name == "openocd":
        m = re.search(r"Open On-Chip Debugger\s+([^\s(]+)", combined)
        if m:
            return f"OpenOCD {m.group(1)}"
    elif tool_name == "clangd":
        m = re.search(r"clangd version\s+([^\s]+)", combined)
        if m:
            return f"clangd {m.group(1)}"
    elif tool_name == "cmake":
        m = re.search(r"cmake version\s+([^\s]+)", combined)
        if m:
            return f"CMake {m.group(1)}"
    elif tool_name == "arm-none-eabi-gcc":
        m = re.search(r"\)\s+([0-9]+\.[0-9]+\.[0-9]+)", first_line)
        if m:
            return f"Arm GNU GCC {m.group(1)}"
    elif tool_name == "arm-none-eabi-gdb":
        m = re.search(r"\)\s+([0-9]+\.[0-9]+[^\s]*)", first_line)
        if m:
            return f"Arm GDB {m.group(1)}"
    elif tool_name == "ninja":
        return f"Ninja {first_line}"
    return first_line[:64]


def default_tools_root() -> str:
    """自适应选择默认工具根目录：优先已存在的非 C 盘（E:/D:/F:），全无则降级 LOCALAPPDATA\\STM32_Tools。"""
    for drive in ("E", "D", "F"):
        if Path(f"{drive}:\\").exists():
            return f"{drive}:\\Tools"
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    return str(local_appdata / "STM32_Tools")


def _extra_local_candidates(executable: str) -> list[Path]:
    """补充扫描常见工具目录（如 D:/E:\\Tools、ArmGNU、Program Files、AppData 等），便于发现未加 PATH 的可用工具。"""
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    prog_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    prog_files_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    roots = [
        Path(r"E:\Tools"),
        Path(r"D:\Tools"),
        Path(r"C:\ArmGNU"),
        Path(r"E:\Qt\Tools\CMake_64\bin"),
        local_appdata / "STM32_Tools",
        local_appdata / "Programs" / "clangd",
        prog_files / "CMake" / "bin",
        prog_files / "LLVM" / "bin",
        prog_files / "Arm GNU Toolchain",
        prog_files_x86 / "Arm GNU Toolchain",
        prog_files_x86 / "GNU Arm Embedded Toolchain",
    ]
    found: list[Path] = []
    for r in roots:
        if not r.exists():
            continue
        direct = r / executable
        if direct.is_file():
            found.append(direct)
        # 限制扫描深度 <= 3 避免大目录卡顿
        try:
            for p1 in r.iterdir():
                if not p1.is_dir():
                    continue
                for sub in (p1 / executable, p1 / "bin" / executable):
                    if sub.is_file():
                        found.append(sub)
                for p2 in p1.iterdir():
                    if p2.is_dir() and (p2 / "bin" / executable).is_file():
                        found.append(p2 / "bin" / executable)
        except OSError:
            continue
    return found


def _vscode_settings_tool_candidates(tool_name: str, settings_path: str) -> list[Path]:
    """只读读取 VS Code settings.json 中已配置的工具路径，作为本地候选补充。"""
    if not settings_path or not Path(settings_path).is_file():
        return []
    try:
        data = read_jsonc_file(settings_path, default={})
    except Exception:
        return []
    if not isinstance(data, dict):
        return []

    raw_paths: list[str] = []
    if tool_name == "clangd" and isinstance(data.get("clangd.path"), str):
        raw_paths.append(data["clangd.path"])
    elif tool_name == "openocd" and isinstance(data.get("cortex-debug.openocdPath"), str):
        raw_paths.append(data["cortex-debug.openocdPath"])
    elif tool_name == "ninja":
        cmake_cfg = data.get("cmake.configureSettings")
        if isinstance(cmake_cfg, dict) and isinstance(cmake_cfg.get("CMAKE_MAKE_PROGRAM"), str):
            raw_paths.append(cmake_cfg["CMAKE_MAKE_PROGRAM"])
    elif tool_name in ("arm-none-eabi-gcc", "arm-none-eabi-gdb"):
        tc_dir = data.get("cortex-debug.armToolchainPath")
        if isinstance(tc_dir, str) and tc_dir.strip():
            raw_paths.append(str(Path(tc_dir) / f"{tool_name}.exe"))

    found: list[Path] = []
    for rp in raw_paths:
        p = Path(rp.strip())
        if p.is_file():
            found.append(p)
    return found


def scan_toolchain(
    user_paths: Optional[list[str]] = None,
    machine_paths: Optional[list[str]] = None,
    vscode_settings_path: str = "",
) -> list[ToolCheckResult]:
    """扫描核心嵌入式工具链命中路径、版本及 PATH 冲突。"""
    if user_paths is None or machine_paths is None:
        user_paths, machine_paths = get_env_paths()

    # Windows 实际 PATH 解析顺序：Machine PATH 在前，User PATH 在后；但为了如实反映命中顺序，按系统规则拼接
    # 注意：部分工具在 User PATH 中前置后，对比顺序需提示冲突
    tool_specs = [
        ("arm-none-eabi-gcc", "arm-none-eabi-gcc.exe"),
        ("arm-none-eabi-gdb", "arm-none-eabi-gdb.exe"),
        ("cmake", "cmake.exe"),
        ("ninja", "ninja.exe"),
        ("openocd", "openocd.exe"),
        ("clangd", "clangd.exe"),
    ]

    results: list[ToolCheckResult] = []
    # Windows 上实际命令行 PATH = Machine PATH + User PATH（但某些终端/用户会优先 User PATH，此处同时记录来源与当前进程 PATH 顺序）
    effective_path_entries = [
        os.path.expandvars(x.strip().strip('"'))
        for x in os.environ.get("PATH", "").split(";")
        if x.strip()
    ]

    for name, exe in tool_specs:
        seen_norm: set[str] = set()
        candidates: list[ToolCandidate] = []

        # 1. 按当前进程实际生效 PATH 顺序收集，以便准确标出 active
        user_norm_set = {os.path.normcase(os.path.normpath(p)) for p in user_paths}
        machine_norm_set = {os.path.normcase(os.path.normpath(p)) for p in machine_paths}

        def _add_candidate(p_exe: Path, source: str) -> None:
            norm = os.path.normcase(str(p_exe.resolve()))
            if norm in seen_norm:
                return
            seen_norm.add(norm)
            ver = _probe_tool_version(name, str(p_exe))
            cand = ToolCandidate(path=str(p_exe.resolve()), source=source, version=ver)
            if name == "openocd":
                c_status, c_note = inspect_openocd_integrity(p_exe)
                cand.status = c_status
                cand.note = c_note
            candidates.append(cand)

        for entry in effective_path_entries:
            p_exe = Path(entry) / exe
            if p_exe.is_file():
                norm_dir = os.path.normcase(os.path.normpath(entry))
                if norm_dir in user_norm_set and norm_dir not in machine_norm_set:
                    src = "User PATH"
                elif norm_dir in machine_norm_set:
                    src = "Machine PATH"
                else:
                    src = "Session PATH"
                _add_candidate(p_exe, src)

        # 补充纯注册表 User/Machine PATH 中存在但当前进程未刷新的项
        for src_label, plist in (("User PATH", user_paths), ("Machine PATH", machine_paths)):
            for entry in plist:
                p_exe = Path(entry) / exe
                if p_exe.is_file():
                    _add_candidate(p_exe, src_label)

        # 2. 补充扫描 VS Code settings.json 已配路径与常见本地目录
        for vs_p in _vscode_settings_tool_candidates(name, vscode_settings_path):
            _add_candidate(vs_p, "VS Code Settings")
        for extra in _extra_local_candidates(exe):
            _add_candidate(extra, "Local Scan")

        path_candidates = [c for c in candidates if c.source not in ("Local Scan", "VS Code Settings")]
        if path_candidates:
            path_candidates[0].active = True
            active_cand = path_candidates[0]
        elif candidates:
            active_cand = candidates[0]
        else:
            active_cand = None

        issues: list[str] = []
        status = "ok"

        if not candidates:
            status = "missing"
            issues.append(f"未在 PATH 或常见目录中找到 {exe}")
        else:
            if not path_candidates:
                status = "warning"
                issues.append(f"本机存在 {active_cand.path}，但未加入 PATH")
            if name == "openocd":
                incomplete_in_path = [c for c in path_candidates if c.status == "conflict"]
                if active_cand and active_cand.status == "conflict":
                    status = "conflict"
                    issues.append(f"当前生效的 OpenOCD 异常：{active_cand.note} ({active_cand.path})")
                if incomplete_in_path:
                    status = "conflict"
                    for bad in incomplete_in_path:
                        msg = f"PATH 存在裁剪版 OpenOCD 冲突：{bad.path}（{bad.note}）"
                        if msg not in issues:
                            issues.append(msg)
                elif len(path_candidates) > 1:
                    status = "warning"
                    issues.append(f"PATH 中存在 {len(path_candidates)} 个 OpenOCD，建议保持完整版优先")
            elif len(path_candidates) > 1:
                status = "warning"
                issues.append(f"PATH 中命中 {len(path_candidates)} 个版本，当前优先：{path_candidates[0].path}")

        results.append(
            ToolCheckResult(
                name=name,
                executable=exe,
                found=bool(candidates),
                active_path=active_cand.path if active_cand else "",
                version=active_cand.version if active_cand else "",
                status=status,
                issues=issues,
                candidates=candidates,
            )
        )

    return results


def scan_hardware() -> tuple[list[HardwareDevice], list[HardwareDevice]]:
    """扫描本机已接入 USB 下载器（CMSIS-DAP / ST-Link / J-Link）与可用串口 COMx。"""
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$items = Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Status -eq 'OK' -and $_.Name } | "
        "Select-Object Name, PNPDeviceID; "
        "$items | ConvertTo-Json -Compress"
    )
    code, out, _ = _run_hidden(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        timeout=8.0,
    )
    if code != 0 or not out:
        return [], []

    try:
        parsed = json.loads(out)
    except json.JSONDecodeError:
        return [], []

    if isinstance(parsed, dict):
        parsed = [parsed]

    probes: list[HardwareDevice] = []
    com_ports: list[HardwareDevice] = []
    seen_probes: set[str] = set()
    seen_coms: set[str] = set()

    for item in parsed:
        name = str(item.get("Name") or "")
        pnp_id = str(item.get("PNPDeviceID") or "")
        upper_all = f"{name} {pnp_id}".upper()

        # 识别 COM 串口
        m_com = re.search(r"\((COM\d+)\)", name, re.IGNORECASE)
        if m_com:
            port = m_com.group(1).upper()
            if port not in seen_coms:
                seen_coms.add(port)
                com_ports.append(HardwareDevice(kind="COM", name=name, port=port, pnp_id=pnp_id))

        # 识别调试下载器
        probe_kind = ""
        iface = ""
        if any(k in upper_all for k in ("CMSIS-DAP", "DAPLINK", "VID_0D28&PID_0204", "VID_C251&PID_F001")):
            probe_kind = "CMSIS-DAP"
            iface = "interface/cmsis-dap.cfg"
        elif any(k in upper_all for k in ("ST-LINK", "STLINK", "VID_0483&PID_374", "VID_0483&PID_375")):
            probe_kind = "ST-Link"
            iface = "interface/stlink.cfg"
        elif any(k in upper_all for k in ("J-LINK", "JLINK", "VID_1366")):
            probe_kind = "J-Link"
            iface = "interface/jlink.cfg"

        if probe_kind:
            # 同一物理设备可能同时枚举出 HID + CDC，以类型+主要名称去重
            key = f"{probe_kind}:{pnp_id.split('&MI_')[0]}"
            if key not in seen_probes:
                seen_probes.add(key)
                probes.append(
                    HardwareDevice(
                        kind=probe_kind,
                        name=name,
                        pnp_id=pnp_id,
                        recommended_interface=iface,
                    )
                )

    com_ports.sort(key=lambda d: int(re.sub(r"\D", "", d.port) or "0"))
    return probes, com_ports


def test_openocd_handshake(
    openocd_path: str,
    interface_cfg: str = "interface/cmsis-dap.cfg",
    target_cfg: str = "target/stm32h7x.cfg",
    timeout: float = 8.0,
) -> HandshakeResult:
    """执行 OpenOCD 硬件握手探测，并输出清晰中文诊断结论。"""
    exe = Path(openocd_path)
    if not exe.is_file():
        return HandshakeResult(
            status="ERROR",
            summary="OpenOCD 路径无效",
            detail=f"未找到可执行文件：{openocd_path}",
            command="",
            raw_output="",
        )

    cmd = [
        str(exe),
        "-f",
        interface_cfg,
        "-f",
        target_cfg,
        "-c",
        "init; targets; shutdown",
    ]
    cmd_str = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    code, out, err = _run_hidden(cmd, timeout=timeout)
    raw = "\n".join(x for x in (out, err) if x).strip()
    low = raw.lower()

    if code == 0 and ("cortex" in low or "dpidr" in low or "targetname" in low or "halted" in low or "running" in low):
        dpidr = re.search(r"SWD DPIDR\s+(0x[0-9a-fA-F]+)", raw)
        chip_hint = f"（SWD DPIDR: {dpidr.group(1)}）" if dpidr else ""
        return HandshakeResult(
            status="CONNECTED",
            summary=f"连上芯片：OpenOCD 与目标 MCU 握手成功{chip_hint}",
            detail=f"下载器配置 {interface_cfg} 与目标 {target_cfg} 通信正常，可直接烧录或进入 Cortex-Debug 调试。",
            command=cmd_str,
            raw_output=raw,
        )

    no_probe_patterns = (
        "unable to find a matching cmsis-dap",
        "open failed",
        "libusb_error",
        "no st-link",
        "cannot find j-link",
        "unable to open",
    )
    if any(p in low for p in no_probe_patterns):
        return HandshakeResult(
            status="NO_PROBE",
            summary="未检测到下载器",
            detail="OpenOCD 未能打开所选 USB 调试器。请检查 USB 连接、驱动（WinUSB/ST-Link）以及接口配置是否匹配。",
            command=cmd_str,
            raw_output=raw,
        )

    probe_only_patterns = (
        "error connecting dp",
        "init mode failed",
        "dp initialization failed",
        "could not find a target",
        "examining",
        "cmsis-dap: swd supported",
        "stlink",
        "j-link",
        "clock speed",
    )
    if any(p in low for p in probe_only_patterns):
        return HandshakeResult(
            status="PROBE_ONLY",
            summary="只连上下载器，未检测到目标芯片",
            detail="已成功打开调试器，但无法与 MCU SWD 通信。请检查目标板供电（3.3V）、SWDIO/SWCLK/GND 接线，或按住 RESET 重试。",
            command=cmd_str,
            raw_output=raw,
        )

    if "can't find" in low and ".cfg" in low:
        return HandshakeResult(
            status="ERROR",
            summary="OpenOCD 缺少目标或接口脚本（疑似裁剪版）",
            detail="OpenOCD 找不到指定的 .cfg 文件，请切换为完整版 xPack OpenOCD 0.12。",
            command=cmd_str,
            raw_output=raw,
        )

    return HandshakeResult(
        status="ERROR",
        summary=f"握手未通过（退出码 {code}）",
        detail="请展开下方原始日志排查具体报错原因。",
        command=cmd_str,
        raw_output=raw,
    )


def detect_cubemx() -> CubeMXInfo:
    """只读检测本机 STM32CubeMX 安装路径。"""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "STMicroelectronics" / "STM32Cube" / "STM32CubeMX" / "STM32CubeMX.exe",
        Path(r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeMX\STM32CubeMX.exe"),
        Path(r"D:\STMicroelectronics\STM32Cube\STM32CubeMX\STM32CubeMX.exe"),
        Path(r"E:\STMicroelectronics\STM32Cube\STM32CubeMX\STM32CubeMX.exe"),
        Path(r"E:\Software\STM32CubeMX\STM32CubeMX.exe"),
        Path(r"E:\Software\STMicroelectronics\STM32Cube\STM32CubeMX\STM32CubeMX.exe"),
    ]
    user_paths, machine_paths = get_env_paths()
    for p in user_paths + machine_paths:
        candidates.append(Path(p) / "STM32CubeMX.exe")

    for cand in candidates:
        if cand.is_file():
            resolved = str(cand.resolve())
            return CubeMXInfo(found=True, exe_path=resolved, note=f"已安装：{resolved}")
    return CubeMXInfo(found=False, note="未在常见路径发现 STM32CubeMX（生成新 CMake 工程时需要）")


def list_installed_keil_packs(rte_path: str) -> list[str]:
    """只读盘点指定 Keil RTEPATH 目录下已安装的 CMSIS Pack 列表（如 Keil.STM32H7xx_DFP 4.1.1）。"""
    if not rte_path:
        return []
    root = Path(rte_path)
    if not root.is_dir():
        return []

    installed: list[str] = []
    try:
        for vendor_dir in sorted(root.iterdir()):
            if not vendor_dir.is_dir() or vendor_dir.name.startswith("."):
                continue
            for pack_dir in sorted(vendor_dir.iterdir()):
                if not pack_dir.is_dir() or pack_dir.name.startswith("."):
                    continue
                versions = sorted(
                    [v.name for v in pack_dir.iterdir() if v.is_dir() and not v.name.startswith(".")],
                    reverse=True,
                )
                if versions:
                    installed.append(f"{vendor_dir.name}.{pack_dir.name} ({', '.join(versions[:2])})")
    except OSError:
        return []
    return installed


def list_local_svd_files(svd_dir: Path | str) -> list[str]:
    """只读盘点指定独立 SVD 目录中已存在的 .svd 文件名。"""
    p = Path(svd_dir)
    if not p.is_dir():
        return []
    try:
        return sorted(f.name for f in p.glob("*.svd") if f.is_file())
    except OSError:
        return []


def compute_readiness_summary(report: EnvironmentReport) -> list[tuple[str, str, str]]:
    """计算 5 项环境就绪总览：返回 [(模块名, 状态 ok/warn/err, 一句话说明)]。"""
    tool_map = {t.name: t for t in report.tools}
    summary: list[tuple[str, str, str]] = []

    # 1. 编译链 (GCC + CMake + Ninja)
    missing_build = [k for k in ("arm-none-eabi-gcc", "cmake", "ninja") if not tool_map.get(k) or not tool_map[k].found]
    if not missing_build:
        summary.append(("编译链", "ok", "GCC + CMake + Ninja 就绪"))
    else:
        summary.append(("编译链", "err", f"缺少 {', '.join(missing_build)}"))

    # 2. 代码补全 (clangd)
    cl = tool_map.get("clangd")
    if cl and cl.found and cl.status == "ok":
        summary.append(("代码补全", "ok", f"{cl.version} 就绪"))
    elif cl and cl.found:
        summary.append(("代码补全", "warn", "本机已装但未进 PATH（可在第 4 页写绝对路径）"))
    else:
        summary.append(("代码补全", "err", "未安装 clangd"))

    # 3. 烧录调试 (OpenOCD 完整版)
    ocd = tool_map.get("openocd")
    has_full_ocd = bool(ocd and any(c.status == "ok" for c in ocd.candidates))
    if ocd and ocd.status == "ok":
        summary.append(("OpenOCD", "ok", "完整版已生效"))
    elif has_full_ocd:
        summary.append(("OpenOCD", "warn", "已有完整版，但 PATH 中存在裁剪版冲突（第 4 页写绝对路径可规避）"))
    else:
        summary.append(("OpenOCD", "err", "缺少完整版 OpenOCD 0.12"))

    # 4. VS Code & CubeMX
    if report.vscode.found:
        cm_tag = " + CubeMX" if report.cubemx.found else ""
        summary.append(("IDE 环境", "ok", f"VS Code{cm_tag} 已定位"))
    else:
        summary.append(("IDE 环境", "err", "未定位到 VS Code"))

    # 5. 硬件下载器
    if report.probes:
        names = ", ".join(p.kind for p in report.probes[:2])
        summary.append(("硬件下载器", "ok", f"已接入 {names}"))
    else:
        summary.append(("硬件下载器", "warn", "未插入下载器（不影响写代码和编译）"))

    return summary


def scan_environment() -> EnvironmentReport:
    """执行完整环境与硬件体检。"""
    vscode = detect_vscode()
    keil = detect_keil()
    cubemx = detect_cubemx()
    hpm_sdks = detect_hpm_sdks()
    proxy = detect_system_proxy()
    raw_user_path = get_raw_user_path()
    user_paths, machine_paths = get_env_paths()
    tools = scan_toolchain(
        user_paths=user_paths,
        machine_paths=machine_paths,
        vscode_settings_path=vscode.settings_json,
    )
    probes, com_ports = scan_hardware()
    return EnvironmentReport(
        vscode=vscode,
        keil=keil,
        proxy=proxy,
        user_path_entries=user_paths,
        machine_path_entries=machine_paths,
        tools=tools,
        probes=probes,
        com_ports=com_ports,
        cubemx=cubemx,
        user_path_length=len(raw_user_path),
        hpm_sdks=hpm_sdks,
    )


def generate_newcomer_acceptance_report(
    env_report: EnvironmentReport,
    ext_summary: Optional[dict] = None,
    handshake_result: Optional[HandshakeResult] = None,
    member_tag: str = "",
) -> str:
    """生成战队新人环境一键验收单（Markdown 纯文本，适合直接发群或存档交差）。"""
    import socket
    from datetime import datetime

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    host = socket.gethostname()
    readiness = compute_readiness_summary(env_report)

    blocking_items: list[str] = []
    lines: list[str] = [
        "# STM32 / 嵌入式 VS Code 开发环境验收单",
        "",
        f"- **成员/备注**：{member_tag.strip() or '（未填写）'}",
        f"- **主机名**：`{host}`",
        f"- **体检时间**：{now_str}",
        "",
        "## 1. 五项就绪总览",
        "| 项目 | 状态 | 结论 |",
        "|---|---|---|",
    ]
    badge_map = {"ok": "PASS", "warn": "WARN", "err": "FAIL"}
    for name, status, detail in readiness:
        lines.append(f"| {name} | **{badge_map.get(status, status)}** | {detail} |")
        if status == "err":
            blocking_items.append(f"{name}: {detail}")

    lines.extend([
        "",
        "## 2. 核心工具链与 PATH 检测",
        "| 工具 | 状态 | 版本 | 命中路径 | 冲突/说明 |",
        "|---|---|---|---|---|",
    ])
    for t in env_report.tools:
        issue_txt = "；".join(t.issues) if t.issues else "正常"
        lines.append(
            f"| `{t.name}` | {t.status.upper()} | {t.version or '-'} | `{t.active_path or '未找到'}` | {issue_txt} |"
        )
        if not t.found and t.name in ("arm-none-eabi-gcc", "cmake", "ninja", "clangd"):
            blocking_items.append(f"缺少核心工具 `{t.name}`")

    lines.extend([
        "",
        "## 3. IDE、SDK 与插件状态",
        f"- **VS Code**：{'已安装 `' + env_report.vscode.code_cmd + '`' if env_report.vscode.found else '未找到'}",
        f"- **STM32CubeMX**：{'已安装 `' + env_report.cubemx.exe_path + '`' if env_report.cubemx.found else '未检测到（如需生成工程请安装）'}",
        f"- **Keil MDK-ARM**：{env_report.keil.note or ('已安装' if env_report.keil.found else '未安装（纯 VS Code 可不需要）')}",
        f"- **先楫 HPM sdk_env**：{len(env_report.hpm_sdks)} 套" + (f"（最新：{env_report.hpm_sdks[0].display_label}）" if env_report.hpm_sdks else ""),
        f"- **User PATH 长度**：{env_report.user_path_length} 字符",
    ])

    if ext_summary:
        missing_ext = ext_summary.get("missing_bundle") or []
        lines.append(
            f"- **VS Code 核心插件全家桶**：{ext_summary.get('bundle_installed', 0)}/{ext_summary.get('bundle_total', 0)}"
            + (f"（缺失：{', '.join(missing_ext)}）" if missing_ext else "（已齐全）")
        )
        lines.append(
            f"- **冲突/冗余/孤儿插件**：冲突 {ext_summary.get('conflict_count', 0)} / 冗余 {ext_summary.get('redundant_count', 0)} / 孤儿 {ext_summary.get('orphan_count', 0)}"
        )
        if missing_ext:
            blocking_items.append(f"缺失 VS Code 核心插件：{', '.join(missing_ext)}")
        if ext_summary.get("conflict_count", 0) > 0:
            blocking_items.append(f"存在 {ext_summary['conflict_count']} 个与 clangd 冲突的插件（建议卸载）")
    else:
        lines.append("- **VS Code 插件**：未扫描（建议切到第 2 页刷新后再导出）")

    lines.extend(["", "## 4. 硬件下载器与 OpenOCD 握手"])
    if env_report.probes:
        for p in env_report.probes:
            lines.append(f"- 下载器：`[{p.kind}]` {p.name}（推荐 `{p.recommended_interface}`）")
    else:
        lines.append("- 下载器：当前未接入 USB 下载器")
    if env_report.com_ports:
        com_list = ", ".join(f"{c.port}({c.name})" for c in env_report.com_ports[:6])
        lines.append(f"- 串口：{com_list}")
    if handshake_result is not None:
        lines.append(f"- **OpenOCD 握手结果**：`[{handshake_result.status}]` {handshake_result.summary}")
    else:
        lines.append("- **OpenOCD 握手结果**：未执行（连板后可在第 1 页点击“执行硬件握手测试”）")

    lines.extend(["", "## 5. 验收结论"])
    if not blocking_items:
        lines.append("- **[PASS] 环境验收通过，可直接开始 STM32 / 嵌入式开发。**")
    else:
        lines.append(f"- **[ACTION REQUIRED] 仍有 {len(blocking_items)} 项需处理：**")
        for idx, b in enumerate(blocking_items, start=1):
            lines.append(f"  {idx}. {b}")

    return "\n".join(lines) + "\n"
