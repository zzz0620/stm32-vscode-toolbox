"""老 SES 工程（.emProject + 工程内冻结的 sdk_support）→ hpm_sdk CMake 工程。

转换规则（对照 rm2027 哨兵工程实测得出）：
- 战队源码 / 头文件目录 / 宏：从 .emProject 的所选配置（Debug / Release）读取，原样写入 CMakeLists.txt。
  头文件目录用 sdk_inc（全局），因为战队板卡的 board.c 也会 include 战队库头文件；
- 编译类型：按 SES 链接脚本名换算（flash_xip.icf → flash_xip，ram_core1.icf → sec_core_img ...）；
- sdk_support 中的驱动 / soc / arch / utils：改用所选 hpm_sdk 的版本；
- FreeRTOS：改用 hpm_sdk 的（内核 API 兼容），配置头文件 FreeRTOSConfig.h 沿用工程自己的；
- CherryUSB：工程自带版本与所选 SDK 不同时（老版本 API 没有 busid 参数，新 SDK 不兼容），连同 components/usb 一起
  原样带进新工程编译，保证战队 USB 代码不用改；
- hpm_math：头文件与软件实现原样带入。硬件 DSP 库只能用 Andes 工具链链接，GNU 工具链下把用到的
  riscv_dsp_cos_f32 等函数换成 libm（cosf / sinf ...）实现；
- 双核：同目录下另一个 .emProject 生成 sec_core_img.c 时，生成 core1 子工程（HPM_BUILD_TYPE=sec_core_img，
  编译后输出 sec_core_img.c）。core0 照旧直接编译工程里已有的 sec_core_img.c，与 SES 的做法一致；
  不在 app.yaml 里登记 linked_project，避免 core1 编不过时连 core0 也编不了。
"""

from __future__ import annotations

import os
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.hpm_support import EmProjectInfo, parse_emproject

_LD_TO_BUILD = {
    "flash_xip": "flash_xip",
    "flash_sdram_xip": "flash_sdram_xip",
    "flash_uf2": "flash_uf2",
    "flash_sdram_uf2": "flash_sdram_uf2",
    "flash": "flash_xip",
    "ram": "ram",
    "ram_core1": "sec_core_img",
}
# hpm_sdk 自己会加的宏，不重复写
_SDK_PROVIDED_DEFINES = (
    "CONFIG_FREERTOS",
    "__freertos_irq_stack_top",
    "CONFIG_DISABLE_GLOBAL_IRQ_ON_STARTUP",
    "FLASH_XIP",
    "FLASH_UF2",
    "FLASH_SDRAM_XIP",
    "BOARD_RUNNING_CORE",
)
# 用 libm 替代 Andes 硬件 DSP 的函数：名字 → (参数列表, 函数体)
_DSP_FALLBACK = {
    "cos_f32": ("float x", "return cosf(x);"),
    "sin_f32": ("float x", "return sinf(x);"),
    "sqrt_f32": ("float x", "return sqrtf(x);"),
    "atan_f32": ("float x", "return atanf(x);"),
    "atan2_f32": ("float y, float x", "return atan2f(y, x);"),
}
_SKIP_PROJECT = {"Output", "build", ".cache", ".vscode", ".git", "__pycache__"}
_VENDOR_DIR = "ses_sdk"


def ses_config_attrs(emp: Path | str, config: str) -> dict[str, str]:
    """合并 solution / project 两级的 Common 与所选配置属性（后者覆盖前者）。"""
    root = ET.parse(emp).getroot()
    out: dict[str, str] = {}
    for el in (root, root.find("project")):
        if el is None:
            continue
        for name in ("Common", config):
            for c in el.findall("configuration"):
                if c.get("Name") == name:
                    out.update(c.attrib)
    return out


def _real_child(parent: Path, name_lower: str) -> Optional[Path]:
    if not parent.is_dir():
        return None
    return next((c for c in parent.iterdir() if c.is_dir() and c.name.lower() == name_lower), None)


def _under(p: Path, root: Optional[Path]) -> bool:
    if root is None:
        return False
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _same_text(a: Path, b: Path) -> bool:
    try:
        return a.read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n") == b.read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n")
    except OSError:
        return False


@dataclass
class SesCore:
    emp: Path
    info: EmProjectInfo
    attrs: dict[str, str]
    build_type: str
    team_sources: list[Path]
    team_includes: list[Path]
    sdk_sources: list[Path]  # 位于 sdk_support 下
    sdk_includes: list[Path]
    defines: list[str]


@dataclass
class SesPlan:
    project_dir: Path
    sdk_support: Optional[Path]
    common_root: Path
    copy_dirs: list[Path]
    core0: SesCore
    core1: Optional[SesCore]
    board_dir: Optional[Path]  # SES 工程编译的板卡目录（sdk_support/boards/<x>）
    vendor: list[str]  # 带进新工程的 sdk_support 子目录（相对 sdk_support）
    sdk_switches: list[str]  # 改用 hpm_sdk 的中间件开关
    dsp_fallback: list[str]
    sec_core_img: Optional[Path]
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        c0 = self.core0
        lines = [
            f"工程：{c0.info.project_name}（{len(c0.team_sources)} 个战队源文件，编译类型 {c0.build_type}）",
            f"双核：{'core1 → ' + self.core1.info.project_name + '（单独子工程；core0 使用现有的 sec_core_img.c）' if self.core1 else '无'}",
            f"板卡目录：{self.board_dir.relative_to(self.project_dir).as_posix() if self.board_dir else '未找到'}",
            "复制：" + ", ".join(d.relative_to(self.common_root).as_posix() or "." for d in self.copy_dirs),
        ]
        if self.sdk_switches:
            lines.append("改用 hpm_sdk：" + ", ".join(self.sdk_switches))
        if self.vendor:
            lines.append("沿用工程自带版本：" + ", ".join(self.vendor))
        if self.dsp_fallback:
            lines.append("硬件 DSP 改用 libm：" + ", ".join(self.dsp_fallback))
        lines += [f"! {w}" for w in self.warnings]
        return "\n".join(lines)


def _load_core(emp: Path, config: str, sdk_support: Optional[Path]) -> SesCore:
    info = parse_emproject(emp, config_name=config)
    attrs = ses_config_attrs(emp, config)
    ld = Path((attrs.get("link_linker_script_file") or "").replace("\\", "/")).stem.lower()
    build_type = _LD_TO_BUILD.get(ld, "flash_xip")
    srcs = [Path(s) for s in info.source_files]
    incs = [Path(i) for i in info.include_dirs if Path(i).is_dir()]
    return SesCore(
        emp=emp,
        info=info,
        attrs=attrs,
        build_type=build_type,
        team_sources=[s for s in srcs if not _under(s, sdk_support)],
        team_includes=[i for i in incs if not _under(i, sdk_support)],
        sdk_sources=[s for s in srcs if _under(s, sdk_support)],
        sdk_includes=[i for i in incs if _under(i, sdk_support)],
        defines=[d for d in info.defines if d.split("=", 1)[0] not in _SDK_PROVIDED_DEFINES],
    )


def _find_core1(core0_emp: Path, config: str) -> Optional[Path]:
    for p in sorted(core0_emp.parent.glob("*.emProject")):
        if p.resolve() == core0_emp.resolve():
            continue
        a = ses_config_attrs(p, config)
        if "sec_core_img" in (a.get("post_build_command") or "") or "ram_core1" in (a.get("link_linker_script_file") or ""):
            return p
    return None


def plan_ses_project(emproject: Path | str, sdk_base: Path | str, config: str = "Debug") -> SesPlan:
    emp = Path(emproject).resolve()
    if not emp.is_file() or emp.suffix.lower() != ".emproject":
        raise ValueError(f"{emp} 不是 SES 工程文件（.emProject）")
    sdk = Path(sdk_base)
    proj = emp.parent
    sdk_support = _real_child(proj, "sdk_support")
    core0 = _load_core(emp, config, sdk_support)
    if core0.build_type == "sec_core_img":
        raise ValueError(f"{emp.name} 是第二核工程（链接到 ram_core1），请选择主核（core0）的 .emProject")
    c1 = _find_core1(emp, config)
    core1 = _load_core(c1, config, sdk_support) if c1 else None
    cores = [core0] + ([core1] if core1 else [])

    # 需要复制的目录：工程目录 + 工程外被引用的兄弟目录（../robofusionlib 等）
    team_paths = [p for c in cores for p in (c.team_sources + c.team_includes)]
    common = Path(os.path.commonpath([str(proj)] + [str(p if p.is_dir() else p.parent) for p in team_paths]))
    copy_dirs: list[Path] = [proj]
    for p in team_paths:
        if _under(p, proj):
            continue
        rel = p.resolve().relative_to(common)
        top = common / rel.parts[0]
        if top not in copy_dirs and top.is_dir():
            copy_dirs.append(top)

    plan = SesPlan(proj, sdk_support, common, copy_dirs, core0, core1, None, [], [], [], None)
    plan.sec_core_img = next((s for s in core0.team_sources if s.name.lower() == "sec_core_img.c"), None)

    # sdk_support 里被编译的部分按目录分类
    groups: dict[str, set[str]] = {}
    for c in cores:
        for s in c.sdk_sources:
            parts = s.resolve().relative_to(sdk_support.resolve()).parts if sdk_support else ()
            if len(parts) >= 2 and parts[0] in ("boards", "middleware", "components"):
                groups.setdefault(f"{parts[0]}/{parts[1]}", set()).add(parts[0])
    for key in sorted(groups):
        kind, name = key.split("/", 1)
        if kind == "boards":
            plan.board_dir = sdk_support / "boards" / name
        elif key == "middleware/FreeRTOS":
            plan.sdk_switches.append("FreeRTOS")
        elif key == "middleware/cherryusb":
            mine = sdk_support / "middleware/cherryusb/core/usbd_core.h"
            theirs = sdk / "middleware/cherryusb/core/usbd_core.h"
            if _same_text(mine, theirs):
                plan.sdk_switches.append("CherryUSB")
            else:
                plan.vendor.append("middleware/cherryusb")
                plan.notes.append("工程自带的 CherryUSB 与所选 SDK 版本不同（API 不兼容），沿用工程自带版本")
        elif key == "middleware/hpm_math":
            plan.vendor.append("middleware/hpm_math")
        elif key == "components/debug_console":
            continue  # hpm_sdk 总会编译自己的 debug_console
        elif key == "components/usb":
            pass  # 跟随 CherryUSB 的决定
        else:
            plan.vendor.append(key)
            plan.warnings.append(f"{key}：未知的 SDK 组件，沿用工程自带版本，若与所选 SDK 冲突需要手动处理")
    if "middleware/cherryusb" in plan.vendor and "components/usb" in groups:
        plan.vendor.append("components/usb")
    if "CherryUSB" in plan.sdk_switches and "components/usb" in groups:
        pass  # SDK 的 CONFIG_USB_DEVICE 会带上 components/usb

    # 硬件 DSP（Andes）→ libm
    if any(d.split("=")[0] == "HPM_EN_MATH_DSP_LIB" for d in core0.defines):
        used: set[str] = set()
        for s in core0.team_sources:
            try:
                used.update(re.findall(r"\bhpm_dsp_(\w+)\s*\(", s.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                pass
        for fn in sorted(used):
            if fn in _DSP_FALLBACK:
                plan.dsp_fallback.append(f"riscv_dsp_{fn}")
            else:
                plan.warnings.append(f"hpm_dsp_{fn}：没有 libm 替代实现，GNU 工具链下会链接失败（需要改用软件实现或继续用 SES）")
    if core0.info.is_andes or (core0.attrs.get("rv_toolchain_prefix") or core0.attrs.get("toolchain_prefix") or "").startswith("andes"):
        plan.notes.append("SES 用的是 Andes 工具链，新工程用 sdk_env 的 GNU riscv32 工具链编译")
    if plan.board_dir is None:
        plan.warnings.append("工程没有编译 sdk_support/boards 下的板卡文件，请在「目标板卡」里自行选择板卡方案")
    return plan


# ----------------------------------------------------------------------
# 生成
# ----------------------------------------------------------------------
def _rel(p: Path, base: Path) -> str:
    return Path(os.path.relpath(p.resolve(), base.resolve())).as_posix()


def _arch_lines(attrs: dict[str, str]) -> list[str]:
    arch = (attrs.get("rv_architecture") or "").strip().lower()
    abi = (attrs.get("rv_abi") or "").strip().lower()
    out = []
    if arch and abi and arch.startswith("rv32"):
        # rv32gc 在 GNU 工具链里写成 rv32imafdc（hpm_sdk 会自动补 _zicsr / _zifencei）
        out += [f"set(RV_ARCH {'rv32imafdc' if arch == 'rv32gc' else arch})", f"set(RV_ABI {abi})"]
    for k, var in (("heap_size", "HEAP_SIZE"), ("stack_size", "STACK_SIZE")):
        v = (attrs.get(k) or attrs.get(f"arm_linker_{k}") or "").strip()
        if v:
            out.append(f"set({var} {v})")
    return out


def _cmake_for_core(
    core: SesCore,
    cmake_dir: Path,
    plan: SesPlan,
    mapfn: Callable[[Path], Path],
    project_name: str,
    extra_pre: list[str],
    extra_srcs: list[Path],
) -> str:
    m = mapfn
    incs: list[str] = []
    vend_root = plan.project_dir / _VENDOR_DIR
    if plan.sdk_support is not None:
        for i in core.sdk_includes:
            rel = i.resolve().relative_to(plan.sdk_support.resolve()).as_posix()
            if rel == "config" or any(rel == v or rel.startswith(v + "/") for v in plan.vendor):
                incs.append(_rel(m(vend_root / rel), cmake_dir))
    incs += [_rel(m(i), cmake_dir) for i in core.team_includes]
    srcs = [_rel(m(s), cmake_dir) for s in core.team_sources]
    if plan.sdk_support is not None:
        for s in core.sdk_sources:
            rel = s.resolve().relative_to(plan.sdk_support.resolve()).as_posix()
            if any(rel.startswith(v + "/") for v in plan.vendor):
                srcs.append(_rel(m(vend_root / rel), cmake_dir))
    srcs += [_rel(m(s), cmake_dir) for s in extra_srcs]
    opts = [o for o in re.split(r"[;\s]+", core.attrs.get("c_additional_options") or "") if o and o not in ("-g",)]
    lines = [
        "cmake_minimum_required(VERSION 3.13)",
        "",
        f"# 由 {core.emp.name}（{core.info.project_name}）转换；源码 / 宏 / 头文件目录与 SES 工程一致",
        *extra_pre,
        *_arch_lines(core.attrs),
    ]
    if "FreeRTOS" in plan.sdk_switches and any(d.split("=")[0] in ("CONFIG_FREERTOS",) for d in core.info.defines):
        lines.append("set(CONFIG_FREERTOS 1)")
    if "CherryUSB" in plan.sdk_switches and any("cherryusb" in s.as_posix().lower() for s in core.sdk_sources):
        lines += ["set(CONFIG_CHERRYUSB 1)", "set(CONFIG_USB_DEVICE 1)"]
        if any("usbd_cdc" in s.name.lower() for s in core.sdk_sources):
            lines.append("set(CONFIG_USB_DEVICE_CDC_ACM 1)")
    lines += [
        "",
        "find_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})",
        "",
        f"project({project_name})",
        "",
        "# 头文件目录用 sdk_inc（全局）：战队板卡 board.c 也会 include 战队库头文件",
        *[f"sdk_inc({x})" for x in dict.fromkeys(incs)],
        "",
        *[f"sdk_compile_definitions(-D{d})" for d in core.defines],
    ]
    if opts:
        lines += ["", f"sdk_compile_options({' '.join(opts)})"]
    if plan.dsp_fallback and core is plan.core0:
        lines += ["sdk_ld_options(\"-lm\")"]
    lines += ["", *[f"sdk_app_src({s})" for s in srcs], ""]
    return "\n".join(lines)


def convert_ses_project(plan: SesPlan, dest_repo: Path) -> tuple[Path, list[str]]:
    """把 plan 中的目录复制到 dest_repo，生成 CMakeLists.txt（含双核 core1 子工程），返回 (core0 CMake 工程目录, 说明)。

    dest_repo 必须不存在或为空；调用方负责后续的板卡复制与 VS Code 配置。
    """
    notes: list[str] = list(plan.notes)
    proj_rel = plan.project_dir.relative_to(plan.common_root)
    sdk_name = plan.sdk_support.name.lower() if plan.sdk_support else ""

    def ignore_project(d: str, names: list[str]) -> set[str]:
        skip = {n for n in names if n in _SKIP_PROJECT or n.lower() == sdk_name or n.lower().endswith((".emsession", ".emproject", ".jlink"))}
        if Path(d).resolve() == plan.project_dir.resolve():
            skip |= {n for n in names if n == "compile_commands.json"}
        return skip

    def ignore_lib(_d: str, names: list[str]) -> set[str]:
        return {n for n in names if n in _SKIP_PROJECT}

    for d in plan.copy_dirs:
        dst = dest_repo / d.relative_to(plan.common_root)
        shutil.copytree(d, dst, ignore=ignore_project if d == plan.project_dir else ignore_lib, dirs_exist_ok=True)
        if d != plan.project_dir:
            notes.append(f"已复制 {d.relative_to(plan.common_root).as_posix()}")
    proj = dest_repo / proj_rel
    src_map = {}  # 源路径 → 新路径
    for d in plan.copy_dirs:
        src_map[d.resolve()] = (dest_repo / d.relative_to(plan.common_root)).resolve()

    def mapped(p: Path) -> Path:
        rp = p.resolve()
        for old, new in src_map.items():
            try:
                return new / rp.relative_to(old)
            except ValueError:
                continue
        return rp

    # 带入 sdk_support 的部分
    vend = proj / _VENDOR_DIR
    if plan.sdk_support is not None:
        cfg = plan.sdk_support / "config"
        if cfg.is_dir():
            shutil.copytree(cfg, vend / "config", dirs_exist_ok=True)
        for v in plan.vendor:
            shutil.copytree(plan.sdk_support / v, vend / v, ignore=shutil.ignore_patterns("*.a", "iar", "segger", "nds_nn", "doc", "docs"), dirs_exist_ok=True)
        if plan.vendor:
            notes.append(f"已把工程自带的 {', '.join(plan.vendor)} 放到 {_VENDOR_DIR}/")
    extra0: list[Path] = []
    if plan.dsp_fallback:
        body = ["/* 由 STM32 VS Code 工具箱生成：GNU 工具链下用 libm 替代 Andes 硬件 DSP 库中的函数 */", "#include <math.h>", ""]
        for fn in plan.dsp_fallback:
            args, impl = _DSP_FALLBACK[fn.replace("riscv_dsp_", "")]
            body.append(f"float {fn}({args}) {{ {impl} }}")
        vend.mkdir(parents=True, exist_ok=True)
        (vend / "toolbox_dsp_compat.c").write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
        extra0.append(vend / "toolbox_dsp_compat.c")

    pre0: list[str] = []
    if plan.core1 is not None:
        c1_dir = proj / ("core1" if not (proj / "core1").exists() else "core1_cmake")
        c1_dir.mkdir(parents=True, exist_ok=True)
        sec = mapped(plan.sec_core_img) if plan.sec_core_img else proj / "sec_core_img.c"
        pre1 = ['set(HPM_BUILD_TYPE "sec_core_img")', f"set(SEC_CORE_IMG_C_ARRAY_OUTPUT ${{CMAKE_CURRENT_SOURCE_DIR}}/{_rel(sec, c1_dir)})"]
        # core1 的源码路径按复制后的位置映射；src_map 存的是源目录前缀
        c1_text = _cmake_for_core(plan.core1, c1_dir, plan, mapped, plan.core1.info.project_name, pre1, [])
        (c1_dir / "CMakeLists.txt").write_text(c1_text, encoding="utf-8", newline="\n")
        notes.append(
            f"已生成第二核子工程 {_rel(c1_dir, proj)}/。core0 直接使用工程里现有的 {_rel(sec, proj)}（与 SES 一致）；"
            f"修改 core1 代码后，在 VS Code 运行任务「core1: Build (更新 sec_core_img.c)」重新生成"
        )
    text = _cmake_for_core(plan.core0, proj, plan, mapped, plan.core0.info.project_name, pre0, extra0)
    (proj / "CMakeLists.txt").write_text(text, encoding="utf-8", newline="\n")
    if plan.dsp_fallback:
        notes.append("硬件 DSP 函数改用 libm：" + ", ".join(plan.dsp_fallback) + "（结果一致，速度比 Andes DSP 慢）")
    notes.append(f"SES 工程文件（.emProject / .emSession）与 {plan.sdk_support.name if plan.sdk_support else 'sdk_support'}/ 未复制，新工程用 CMake + 所选 hpm_sdk")
    return proj, notes


__all__ = ["SesCore", "SesPlan", "convert_ses_project", "plan_ses_project", "ses_config_attrs"]
