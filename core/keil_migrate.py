"""旧 Keil MDK (.uvprojx) 迁移：解析、模式 A（零侵入 .clangd）、模式 B（迁入 CMake）、
Keil → GCC 兼容体检与本机 CMSIS-DSP GCC 静态库编译。"""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.backup import BackupManager
from core.chip_db import CoreProfile, guess_core_profile, guess_mcpu, guess_openocd_target, profile_from_flags
from core.cmake_ops import (
    append_link_library,
    detect_target_cpu_flags,
    inject_cmake_lists,
    iter_project_files,
    parse_cmake_commands,
)
from core.paths import local_appdata
from core.proc import CancelToken, check_cancel, run_process
from core.textio import read_text_keep_newline, write_text_atomic
from core.vscode_workspace import clangd_yaml, write_text_with_backup

LogCallback = Callable[[str], None]


@dataclass
class UvprojxInfo:
    uvprojx_path: str
    project_root: str
    target_name: str
    device: str
    mcpu: str
    openocd_target: str
    defines: list[str]
    include_paths: list[str]
    all_sources: list[str]
    user_sources: list[str]
    skipped_files: list[str]
    warnings: list[str] = field(default_factory=list)
    targets: list[str] = field(default_factory=list)


# ----------------------------------------------------------------------
# .uvprojx 解析
# ----------------------------------------------------------------------
def _norm_rel_from_uvprojx(uvprojx_dir: Path, project_root: Path, raw_rel: str) -> str:
    cleaned = raw_rel.strip().replace("\\", "/")
    if not cleaned:
        return ""
    resolved = (uvprojx_dir / cleaned).resolve()
    try:
        return resolved.relative_to(project_root.resolve()).as_posix()
    except ValueError:
        try:
            return os.path.relpath(resolved, project_root.resolve()).replace("\\", "/")
        except ValueError:
            return resolved.as_posix()


def _split_defines(raw: str) -> list[str]:
    """按逗号/空白切分 Keil 宏定义，保留引号内的逗号与空格（如 VER="1, 2"）。"""
    out: list[str] = []
    buf: list[str] = []
    in_q = False
    for ch in raw:
        if ch == '"':
            in_q = not in_q
            buf.append(ch)
        elif not in_q and (ch in ",;" or ch.isspace()):
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return [d.strip() for d in out if d.strip()]


def parse_uvprojx(uvprojx_path: Path | str, target_name: str = "") -> UvprojxInfo:
    """解析 Keil MDK .uvprojx，提取芯片、宏定义、头文件路径与源码清单（可指定 Target）。"""
    uv_file = Path(uvprojx_path).resolve()
    if not uv_file.is_file():
        raise FileNotFoundError(f"未找到 .uvprojx 文件：{uv_file}")

    uv_dir = uv_file.parent
    project_root = uv_dir.parent if uv_dir.name.lower() in ("mdk-arm", "keil", "uv4", "uv5") else uv_dir

    root = ET.parse(uv_file).getroot()
    targets = root.findall(".//Targets/Target")
    if not targets:
        raise ValueError("无效的 .uvprojx 文件：未找到 <Target> 节点")
    names = [(t.findtext("TargetName") or "").strip() for t in targets]
    target = targets[0]
    if target_name:
        for t, n in zip(targets, names):
            if n == target_name:
                target = t
                break

    tname = (target.findtext("TargetName") or uv_file.stem).strip()
    device = (target.findtext(".//TargetOption/TargetCommonOption/Device") or "").strip()
    mcpu = guess_mcpu(device)
    openocd_target = guess_openocd_target(device)

    define_raw = target.findtext(".//TargetArmAds/Cads/VariousControls/Define") or ""
    inc_raw = target.findtext(".//TargetArmAds/Cads/VariousControls/IncludePath") or ""
    defines = _split_defines(define_raw)
    include_paths: list[str] = []
    seen_inc: set[str] = set()
    for part in inc_raw.split(";"):
        rel = _norm_rel_from_uvprojx(uv_dir, project_root, part)
        if rel and rel not in seen_inc:
            seen_inc.add(rel)
            include_paths.append(rel)

    all_sources: list[str] = []
    user_sources: list[str] = []
    skipped_files: list[str] = []
    warnings: list[str] = []
    seen_src: set[str] = set()

    for group in target.findall(".//Groups/Group"):
        g_excluded = (group.findtext(".//GroupOption/CommonProperty/IncludeInBuild") or "").strip() == "0"
        for f in group.findall("./Files/File"):
            raw = (f.findtext("FilePath") or "").strip()
            if not raw:
                continue
            low = raw.lower()
            f_excluded = (f.findtext(".//FileOption/CommonProperty/IncludeInBuild") or "").strip() == "0"
            if g_excluded or f_excluded:
                skipped_files.append(f"{raw}（Keil 中已设为不参与编译）")
                continue
            if low.endswith((".s", ".asm", ".sct", ".lib")):
                skipped_files.append(f"{raw}（Keil 专属启动/链接/库文件，不自动转换）")
                continue
            rel = _norm_rel_from_uvprojx(uv_dir, project_root, raw)
            if not rel or rel in seen_src:
                continue
            seen_src.add(rel)
            if rel.lower().endswith((".c", ".cpp", ".cc", ".cxx")):
                all_sources.append(rel)
                top = rel.split("/", 1)[0].lower()
                if top not in ("drivers", "middlewares", "core", "src", "inc", "mdk-arm"):
                    user_sources.append(rel)

    if not mcpu:
        warnings.append(f"未能从器件名「{device or '空'}」识别 Cortex-M 内核，生成 .clangd / 编 DSP 库前请手动确认内核。")
    if skipped_files:
        warnings.append(
            f"已跳过 {len(skipped_files)} 个文件（Keil 专属 .s/.sct/.lib 或未参与编译）："
            "迁移至 CMake 时请使用 CubeMX 生成的 GCC 启动文件与 .ld 链接脚本，不要硬转 Keil 汇编与 .sct。"
        )
    if any("RVDS" in inc for inc in include_paths):
        warnings.append("检测到 FreeRTOS RVDS 移植路径（portable/RVDS/...）：迁入 GCC CMake 时须由 CubeMX 切换为 GCC 移植层。")
    if len(targets) > 1:
        warnings.append(f"该工程有 {len(targets)} 个 Target（{', '.join(names)}），当前解析的是「{tname}」。")

    return UvprojxInfo(
        uvprojx_path=str(uv_file),
        project_root=str(project_root),
        target_name=tname,
        device=device or "STM32",
        mcpu=mcpu,
        openocd_target=openocd_target,
        defines=defines,
        include_paths=include_paths,
        all_sources=all_sources,
        user_sources=user_sources,
        skipped_files=skipped_files,
        warnings=warnings,
        targets=names,
    )


def generate_clangd_for_keil_mode_a(
    info: UvprojxInfo,
    arm_gcc_exe: str = "",
    backup_mgr: Optional[BackupManager] = None,
    mcpu_override: str = "",
) -> Path:
    """模式 A（零侵入）：在旧 Keil 工程根目录生成自包含 .clangd。"""
    mcpu = mcpu_override or info.mcpu
    if not mcpu:
        raise ValueError(f"无法识别器件「{info.device}」的内核，请先手动选择 Cortex-M 内核。")
    root = Path(info.project_root)
    flags: list[str] = [
        "--target=arm-none-eabi",
        f"-mcpu={mcpu}",
        "-mthumb",
        "-D__CC_ARM",
        "-D__STATIC_INLINE=static inline",
        "-D__ASM=__asm",
        "-D__IO=volatile",
    ]
    flags += [f"-D{d}" for d in info.defines]
    flags += [f"-I{inc}" for inc in info.include_paths]
    if arm_gcc_exe and Path(arm_gcc_exe).is_file():
        sys_inc = Path(arm_gcc_exe).parent.parent / "arm-none-eabi" / "include"
        if sys_inc.is_dir():
            flags.append(f"-isystem{sys_inc.as_posix()}")

    target = root / ".clangd"
    write_text_with_backup(
        target,
        clangd_yaml(add_flags=flags, suppress_path_regex="Drivers/.*"),
        backup_mgr,
        tag="clangd_keil_mode_a",
        description="更新 Keil 模式 A .clangd 前备份",
    )
    return target


def _cubemx_managed_sources(target_root: Path) -> set[str]:
    """读取 cmake/stm32cubemx/CMakeLists.txt 中已登记的源文件（按工程相对路径归一化）。"""
    cm = target_root / "cmake" / "stm32cubemx" / "CMakeLists.txt"
    if not cm.is_file():
        return set()
    text, _ = read_text_keep_newline(cm)
    managed: set[str] = set()
    try:
        cmds = parse_cmake_commands(text)
    except ValueError:
        return set()
    for cmd in cmds:
        for a in cmd.args:
            v = a.value.replace("\\", "/")
            for prefix in ("${CMAKE_CURRENT_SOURCE_DIR}/../../", "${CMAKE_SOURCE_DIR}/", "${PROJECT_SOURCE_DIR}/", "../../"):
                if v.startswith(prefix):
                    v = v[len(prefix):]
                    break
            if v.lower().endswith((".c", ".cpp", ".cc", ".cxx")):
                managed.add(os.path.normcase(v))
    return managed


def migrate_keil_to_cmake_mode_b(
    info: UvprojxInfo,
    target_cmake_path: Path | str,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, list[str]]:
    """模式 B：把旧 Keil 业务 .c、业务头目录与额外宏合并写入新 CMakeLists.txt。

    旧工程与新工程不在同一目录时，源码路径会换算成相对新 CMakeLists.txt 的路径。
    """
    target_root = Path(target_cmake_path).resolve().parent
    src_root = Path(info.project_root).resolve()
    managed = _cubemx_managed_sources(target_root)

    def _to_target_rel(rel: str) -> Optional[str]:
        if (target_root / rel).exists():
            return rel
        abs_p = (src_root / rel)
        if not abs_p.exists():
            return None
        try:
            return os.path.relpath(abs_p, target_root).replace("\\", "/")
        except ValueError:
            return abs_p.as_posix()

    filtered_sources: list[str] = []
    for src in info.user_sources:
        if os.path.normcase(src) in managed:
            continue
        mapped = _to_target_rel(src)
        if mapped:
            filtered_sources.append(mapped)

    filtered_includes: list[str] = []
    for inc in info.include_paths:
        low = inc.lower()
        top = low.split("/", 1)[0]
        if "rvds" in low or top in ("drivers", "middlewares", "core", "inc", "src", "mdk-arm"):
            continue
        mapped = _to_target_rel(inc)
        if mapped:
            filtered_includes.append(mapped)

    keil_only_prefixes = ("__CC_ARM", "__ARMCC_", "__UVISION", "__TARGET_FPU", "__FPU_USED", "__MICROLIB")
    filtered_defines: list[str] = []
    seen_defs: set[str] = set()
    for d in info.defines:
        up = d.upper()
        if up == "USE_HAL_DRIVER" or up.startswith("STM32"):
            continue
        if any(up.startswith(pref) for pref in keil_only_prefixes):
            continue
        if d not in seen_defs:
            seen_defs.add(d)
            filtered_defines.append(d)

    result = inject_cmake_lists(
        cmake_path=target_cmake_path,
        sources=filtered_sources,
        include_dirs=filtered_includes,
        defines=filtered_defines,
        backup_mgr=backup_mgr,
    )
    result["skipped_files"] = list(info.skipped_files)
    result["warnings"] = list(info.warnings)
    return result


# ----------------------------------------------------------------------
# Keil → GCC 兼容体检
# ----------------------------------------------------------------------
@dataclass
class KeilGccCompatIssue:
    category: str  # "stdint_conflict" | "keil_keyword" | "cmsis_dsp" | "rvds_residual"
    severity: str  # "error" | "warning" | "info"
    file_rel: str
    line_no: int
    detail: str
    suggestion: str


@dataclass
class KeilGccCompatReport:
    project_dir: str
    issues: list[KeilGccCompatIssue] = field(default_factory=list)
    needs_cmsis_dsp: bool = False
    has_packed_usage: bool = False
    has_manual_stdint: bool = False
    has_gcc_dsp_lib: bool = False
    summary: str = ""


_MANUAL_STDINT_RE = re.compile(
    r"^\s*typedef\s+(?:(?:const|volatile)\s+)*(?:(?:signed|unsigned)\s+)?"
    r"(?:char|short(?:\s+int)?|int|long(?:\s+long)?(?:\s+int)?|__int64)\s+(u?int(?:8|16|32|64)_t)\s*;"
)
_KEIL_KEYWORD_RE = re.compile(r"(?<![A-Za-z0-9_])(__packed|__align\s*\(|__irq|__swi|__value_in_regs|__weak)(?![A-Za-z0-9_])")
_ARM_MATH_INC_RE = re.compile(r'#\s*include\s*[<"]arm_math(?:_types)?\.h[>"]')
_GCC_DSP_LIB_RE = re.compile(r"(?:lib)?arm_cortexM[0-9a-zA-Z_]*_math[0-9a-zA-Z_]*\.a|CMSISDSP\b", re.IGNORECASE)


def strip_c_comments(text: str) -> str:
    """去掉 C/C++ 注释（保留换行使行号不变，跳过字符串与字符字面量）。"""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            q = c
            j = i + 1
            while j < n and text[j] != q and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append("\n" * text.count("\n", i, j))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


_COMPAT_SKIP_DIRS = ("drivers", "middlewares", "mdk-arm", "output", "cmake", "objects", "listings", "rte")


def scan_keil_gcc_compatibility(
    project_dir: Path | str,
    uvprojx_info: Optional[UvprojxInfo] = None,
    cancel: Optional[CancelToken] = None,
) -> KeilGccCompatReport:
    """扫描旧 Keil 迁入 GCC 的高频兼容坑并输出行号级诊断（先剔除注释，避免注释里的关键字误报）。"""
    root = Path(project_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"工程目录不存在：{root}")

    issues: list[KeilGccCompatIssue] = []
    needs_dsp = False
    has_packed = False
    has_manual_stdint = False

    cmake_file = root / "CMakeLists.txt"
    cmake_text = cmake_file.read_text(encoding="utf-8", errors="ignore") if cmake_file.is_file() else ""
    cmake_code = "\n".join(ln.split("#", 1)[0] for ln in cmake_text.splitlines())
    has_gcc_dsp_lib = bool(_GCC_DSP_LIB_RE.search(cmake_code))
    if "ARM_MATH_CM" in cmake_code:
        needs_dsp = True
    if uvprojx_info and any(d.upper().startswith("ARM_MATH_") for d in uvprojx_info.defines):
        needs_dsp = True

    rvds_dir = root / "Middlewares" / "Third_Party" / "FreeRTOS" / "Source" / "portable" / "RVDS"
    if rvds_dir.is_dir():
        issues.append(
            KeilGccCompatIssue(
                "rvds_residual",
                "warning",
                rvds_dir.relative_to(root).as_posix(),
                0,
                "检测到 Keil FreeRTOS RVDS 移植目录残留",
                "确保 CMake 只编译 portable/GCC 移植层（勿把 portable/RVDS 加入 Include 或源码）",
            )
        )

    packed_hits = 0
    for fpath in iter_project_files(root, (".c", ".h", ".cpp", ".hpp"), _COMPAT_SKIP_DIRS):
        check_cancel(cancel)
        rel = fpath.relative_to(root).as_posix()
        try:
            code = strip_c_comments(fpath.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        file_packed_reported = False
        for idx, line in enumerate(code.splitlines(), start=1):
            m_std = _MANUAL_STDINT_RE.search(line)
            if m_std:
                has_manual_stdint = True
                issues.append(
                    KeilGccCompatIssue(
                        "stdint_conflict",
                        "error",
                        rel,
                        idx,
                        f"手写 typedef {m_std.group(1)} 与 GCC newlib <stdint.h> 冲突",
                        "改用 #include <stdint.h> 替换手写基础整数 typedef（Keil 与 GCC 双向兼容）",
                    )
                )
            if not file_packed_reported:
                m_kw = _KEIL_KEYWORD_RE.search(line)
                if m_kw:
                    has_packed = True
                    packed_hits += 1
                    file_packed_reported = True
                    if packed_hits <= 30:
                        issues.append(
                            KeilGccCompatIssue(
                                "keil_keyword",
                                "warning",
                                rel,
                                idx,
                                f"检测到 Keil 专属关键字 {m_kw.group(1).strip()}",
                                "__packed 改为 struct __attribute__((packed)) 或 CMSIS 通用 __PACKED_STRUCT；"
                                "__weak 改为 __attribute__((weak)) 或 CMSIS __WEAK；切勿把 __packed 定义为空宏以免破坏通信协议字节对齐",
                            )
                        )
            if not needs_dsp and _ARM_MATH_INC_RE.search(line):
                needs_dsp = True

    if needs_dsp and not has_gcc_dsp_lib:
        issues.append(
            KeilGccCompatIssue(
                "cmsis_dsp",
                "error",
                "CMakeLists.txt",
                0,
                "工程引用了 arm_math.h / ARM_MATH_*，但未链接 GCC 版 CMSIS-DSP 静态库 (.a)",
                "点击「一键编库并链接 CMSIS-DSP (.a)」，用本机 ARM.CMSIS-DSP Pack 源码编译",
            )
        )

    err_cnt = sum(1 for x in issues if x.severity == "error")
    warn_cnt = sum(1 for x in issues if x.severity == "warning")
    summary = (
        "Keil → GCC 兼容体检通过：未发现 stdint 冲突、Keil 专属关键字或 CMSIS-DSP 缺库风险。"
        if not issues
        else f"共检出 {len(issues)} 项兼容风险（阻断级 {err_cnt} 项 / 警告 {warn_cnt} 项）。"
    )
    return KeilGccCompatReport(str(root), issues, needs_dsp, has_packed, has_manual_stdint, has_gcc_dsp_lib, summary)


# ----------------------------------------------------------------------
# CMSIS-DSP GCC 静态库
# ----------------------------------------------------------------------
def _version_key(name: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", name)
    return tuple(int(x) for x in nums) if nums else (0,)


def _latest_version_dir(base: Path) -> Optional[Path]:
    if not base.is_dir():
        return None
    dirs = [d for d in base.iterdir() if d.is_dir()]
    return max(dirs, key=lambda d: _version_key(d.name)) if dirs else None


def locate_cmsis_dsp(packs_dirs: list[str], project_dir: Path) -> tuple[Path, Path]:
    """返回 (CMSIS-DSP 版本根目录, CMSIS Core Include 目录)。"""
    roots = [Path(p) for p in packs_dirs if p] + [local_appdata() / "Arm" / "Packs"]
    dsp_root: Optional[Path] = None
    core_inc: Optional[Path] = None
    for pk in roots:
        if dsp_root is None:
            cand = _latest_version_dir(pk / "ARM" / "CMSIS-DSP")
            if cand is not None and (cand / "Source").is_dir():
                dsp_root = cand
        if core_inc is None:
            cand = _latest_version_dir(pk / "ARM" / "CMSIS")
            if cand is not None and (cand / "CMSIS" / "Core" / "Include").is_dir():
                core_inc = cand / "CMSIS" / "Core" / "Include"
    if dsp_root is None:
        raise FileNotFoundError("未在本机 Arm Packs 中找到 ARM/CMSIS-DSP 源码；请先在「工具链与离线包」页下载 ARM.CMSIS-DSP Pack。")
    if core_inc is None:
        for cand in (project_dir / "Drivers" / "CMSIS" / "Include", project_dir / "Drivers" / "CMSIS" / "Core" / "Include"):
            if cand.is_dir():
                core_inc = cand
                break
    if core_inc is None:
        raise FileNotFoundError("未找到 CMSIS Core/Include 目录（Packs 中的 ARM.CMSIS 或工程 Drivers/CMSIS/Include）。")
    return dsp_root, core_inc


def dsp_group_sources(dsp_root: Path, include_f16: bool = False) -> list[Path]:
    """CMSIS-DSP 官方「分组聚合源文件」：Source/<组>/<组>.c 会 #include 本组全部实现，传递依赖一次带齐。"""
    src_root = dsp_root / "Source"
    files: list[Path] = []
    for group in sorted(d for d in src_root.iterdir() if d.is_dir()):
        main = group / f"{group.name}.c"
        if main.is_file():
            files.append(main)
        if include_f16:
            f16 = group / f"{group.name}F16.c"
            if f16.is_file():
                files.append(f16)
    return files


def resolve_dsp_core_profile(project_dir: Path, mcpu_hint: str = "") -> CoreProfile:
    """优先读取工程真实编译参数，其次按芯片名推断；都无法确定时报错，绝不默认 M4 硬浮点。"""
    flags = detect_target_cpu_flags(project_dir)
    if flags.get("mcpu"):
        # 工程参数没写 -mfloat-abi 时 GCC 默认就是 soft，必须按 soft 编库，否则链接报 VFP 寄存器参数不匹配
        prof = profile_from_flags(flags["mcpu"], flags.get("mfpu", ""), flags.get("mfloat-abi", "") or "soft")
        if prof is not None:
            return prof
    if mcpu_hint:
        prof = profile_from_flags(mcpu_hint)
        if prof is not None:
            return prof
    from core.cmake_ops import detect_project_name_and_chip

    _, chip = detect_project_name_and_chip(project_dir)
    prof = guess_core_profile(chip) if chip else None
    if prof is None:
        raise ValueError("无法确定目标内核（工程编译参数与芯片型号均未识别），请先编译一次工程或填写芯片型号。")
    return prof


def build_cmsis_dsp_gcc_static_lib(
    project_dir: Path | str,
    arm_gcc_bin_dir: str,
    mcpu: str = "",
    packs_dir: str = "",
    out_rel: str = "",
    link_to_cmake: bool = True,
    include_f16: bool = False,
    backup_mgr: Optional[BackupManager] = None,
    log_cb: Optional[LogCallback] = None,
    cancel: Optional[CancelToken] = None,
) -> dict[str, object]:
    """用本机 ARM.CMSIS-DSP Pack 源码编译与工程 ABI 一致的 GCC 静态库 (.a)，并可写入 CMakeLists.txt。"""
    proj = Path(project_dir).resolve()
    gcc_bin = Path(arm_gcc_bin_dir)
    gcc_exe = gcc_bin / "arm-none-eabi-gcc.exe"
    ar_exe = gcc_bin / "arm-none-eabi-ar.exe"
    if not gcc_exe.is_file() or not ar_exe.is_file():
        raise FileNotFoundError(f"未找到 arm-none-eabi-gcc / ar：{gcc_bin}")

    dsp_root, core_inc = locate_cmsis_dsp([packs_dir], proj)
    profile = resolve_dsp_core_profile(proj, mcpu)
    sources = dsp_group_sources(dsp_root, include_f16=include_f16)
    if not sources:
        raise RuntimeError(f"{dsp_root / 'Source'} 下未找到分组聚合源文件（如 BasicMathFunctions.c）。")

    default_name = f"libarm_cortex{profile.lib_suffix}_math_gcc.a"
    target_rel = out_rel.strip().replace("\\", "/") if out_rel.strip() else f"lib/{default_name}"
    out_lib = (proj / target_rel).resolve()
    try:
        out_lib.relative_to(proj)
    except ValueError:
        raise ValueError(f"输出路径必须位于工程目录内：{target_rel}") from None

    inc_flags = [f"-I{(dsp_root / 'Include').as_posix()}", f"-I{core_inc.as_posix()}"]
    if (dsp_root / "PrivateInclude").is_dir():
        inc_flags.append(f"-I{(dsp_root / 'PrivateInclude').as_posix()}")
    base_flags = [*profile.gcc_flags, "-O2", "-ffunction-sections", "-fdata-sections", "-Wno-unused", *inc_flags]
    if log_cb:
        log_cb(f"CMSIS-DSP {dsp_root.name}：按 {' '.join(profile.gcc_flags)} 编译 {len(sources)} 个分组源文件 ...")

    with tempfile.TemporaryDirectory(prefix="cmsis_dsp_build_") as tmp:
        tmp_dir = Path(tmp)

        def _compile(cf: Path) -> str:
            check_cancel(cancel)
            obj = tmp_dir / f"{cf.stem}.o"
            res = run_process([str(gcc_exe), *base_flags, "-c", str(cf), "-o", str(obj)], timeout=300, cancel=cancel)
            if res.returncode != 0:
                raise RuntimeError(f"编译 {cf.name} 失败：{res.combined[-2000:]}")
            if log_cb:
                log_cb(f"  [OK] {cf.name}")
            return str(obj)

        workers = max(1, min(len(sources), os.cpu_count() or 2))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            objs = list(pool.map(_compile, sources))

        # 静态库先打包到输出目录旁的临时文件（与目标同一磁盘），再原子替换；
        # 不能从 %TEMP% 直接 os.replace，工程在其他盘时会报 WinError 17。
        out_lib.parent.mkdir(parents=True, exist_ok=True)
        tmp_lib = out_lib.with_name(out_lib.name + ".tmp")
        tmp_lib.unlink(missing_ok=True)
        try:
            res = run_process([str(ar_exe), "rcs", str(tmp_lib), *objs], timeout=120, cancel=cancel)
            if res.returncode != 0:
                raise RuntimeError(f"打包静态库失败：{res.combined}")
            if backup_mgr is not None:
                backup_mgr.backup_file(out_lib, tag="cmsis_dsp_lib", description="生成/更新 CMSIS-DSP 静态库前备份")
            os.replace(tmp_lib, out_lib)
        finally:
            tmp_lib.unlink(missing_ok=True)

    cmake_linked = False
    cmake_file = proj / "CMakeLists.txt"
    if link_to_cmake and cmake_file.is_file():
        text, newline = read_text_keep_newline(cmake_file)
        new_text, changed = append_link_library(text, f"${{CMAKE_CURRENT_SOURCE_DIR}}/{target_rel}")
        if changed:
            parse_cmake_commands(new_text)
            if backup_mgr is not None:
                backup_mgr.backup_file(cmake_file, tag="cmake_link_dsp", description="链接 CMSIS-DSP 静态库前备份")
            write_text_atomic(cmake_file, new_text, newline=newline)
            cmake_linked = True

    return {
        "lib_path": str(out_lib),
        "lib_rel": target_rel,
        "size_bytes": out_lib.stat().st_size,
        "compiled_sources": [c.name for c in sources],
        "dsp_version": dsp_root.name,
        "cmake_linked": cmake_linked,
        "gcc_flags": profile.gcc_flags,
    }
