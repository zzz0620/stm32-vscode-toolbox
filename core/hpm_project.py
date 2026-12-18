"""先楫新建工程流程：板卡方案 + 来源（空白 / SDK 例程 / 战队模板）+ 中间件 → 可直接编译的 CMake 工程。

生成的工程自带板卡目录 ``boards/<板卡>/``，CMakeLists.txt 在 find_package 之前写好 BOARD / BOARD_SEARCH_PATH
的默认值，所以不依赖 start_gui，也不依赖本机板卡方案库，提交 Git 后队友直接能编。
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from core.hpm_board import HpmBoard, HpmSample, _board_in_dir, create_hpm_project, validate_project_name

TOOLBOX_MARK = "STM32 VS Code 工具箱"
_SKIP_COPY = {".git", "build", "Output", ".cache", "__pycache__", ".vscode"}
_BUILD_DIR_RE = re.compile(r".+_(flash|ram)\w*_(debug|release)$", re.I)


@dataclass(frozen=True)
class Middleware:
    key: str
    title: str
    cmake_sets: tuple[str, ...]
    detect: str  # CMakeLists 里已有则跳过
    config_header: str = ""  # 需要的配置头文件
    header_src: str = ""  # SDK 中的来源（相对 hpm_sdk）
    defines: tuple[str, ...] = ()
    note: str = ""


MIDDLEWARES: dict[str, Middleware] = {
    "freertos": Middleware(
        "freertos",
        "FreeRTOS",
        ("set(CONFIG_FREERTOS 1)",),
        r"set\s*\(\s*CONFIG_FREERTOS\b",
        "FreeRTOSConfig.h",
        "samples/rtos/freertos/freertos_hello/src/FreeRTOSConfig.h",
        ("-DUSE_NONVECTOR_MODE=1", "-DDISABLE_IRQ_PREEMPTIVE=1"),
        "FreeRTOSConfig.h 复制自 SDK 例程，堆大小等参数按需修改",
    ),
    "cherryusb_cdc": Middleware(
        "cherryusb_cdc",
        "CherryUSB 虚拟串口（CDC ACM）",
        ("set(CONFIG_CHERRYUSB 1)", "set(CONFIG_USB_DEVICE 1)", "set(CONFIG_USB_DEVICE_CDC_ACM 1)"),
        r"set\s*\(\s*CONFIG_CHERRYUSB\b",
        "usb_config.h",
        "samples/cherryusb/config/usb_config.h",
        (),
        "只打开协议栈；收发代码可参考 SDK 例程 cherryusb/device/cdc_acm/cdc_acm_vcom",
    ),
    "hpm_math": Middleware(
        "hpm_math",
        "hpm_math 数学库（软件实现）",
        ("set(CONFIG_HPM_MATH 1)", 'set(SES_TOOLCHAIN_VARIANT "Andes")'),
        r"set\s*\(\s*CONFIG_HPM_MATH\b",
        note="使用 GNU 工具链时只能用软件实现；硬件 DSP（CONFIG_HPM_MATH_DSP）需要 Andes nds 工具链，GNU 工具链下链接会失败",
    ),
}


# ----------------------------------------------------------------------
# CMakeLists 改写
# ----------------------------------------------------------------------
def _find_package_line(text: str) -> int:
    m = re.search(r"^[ \t]*find_package\s*\(\s*hpm-sdk\b", text, re.M)
    if not m:
        raise ValueError("CMakeLists.txt 中没有 find_package(hpm-sdk ...)，不是 hpm_sdk 工程")
    return m.start()


def _project_line_end(text: str) -> int:
    m = re.search(r"^[ \t]*project\s*\([^)]*\)[^\n]*\n?", text, re.M)
    if not m:
        raise ValueError("CMakeLists.txt 中没有 project(...)")
    return m.end()


def patch_project_cmake(cmake_path: Path, board_name: str, middleware: Iterable[str], need_inc: bool) -> list[str]:
    """在 find_package 前写入 BOARD / BOARD_SEARCH_PATH 默认值与中间件开关，在 project() 后写入头文件目录与宏。返回所做的修改。"""
    text = cmake_path.read_text(encoding="utf-8", errors="surrogateescape")
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    changes: list[str] = []
    if f"# >>> {TOOLBOX_MARK}" in text:
        return changes  # 已处理过，保持幂等
    pre = [
        f"# >>> {TOOLBOX_MARK}：板卡与中间件（命令行 -DBOARD / -DBOARD_SEARCH_PATH 会覆盖这里的默认值）",
        "if(NOT DEFINED BOARD_SEARCH_PATH)",
        "    set(BOARD_SEARCH_PATH ${CMAKE_CURRENT_SOURCE_DIR}/boards)",
        "endif()",
        "if(NOT DEFINED BOARD)",
        f"    set(BOARD {board_name})",
        "endif()",
    ]
    post: list[str] = []
    defines: list[str] = []
    for key in middleware:
        mw = MIDDLEWARES[key]
        if re.search(mw.detect, text):
            changes.append(f"{mw.title}：CMakeLists.txt 已启用，未重复添加")
            continue
        pre += list(mw.cmake_sets)
        defines += [d for d in mw.defines if d not in text and d not in defines]
        changes.append(f"已启用 {mw.title}")
    pre.append(f"# <<< {TOOLBOX_MARK}")
    if need_inc and not re.search(r"^\s*sdk_inc\s*\(\s*inc\s*\)", text, re.M):
        post.append("sdk_inc(inc)")
    post += [f"sdk_compile_definitions({d})" for d in defines]
    pos = _find_package_line(text)
    text = text[:pos] + "\n".join(pre) + "\n\n" + text[pos:]
    if post:
        end = _project_line_end(text)
        block = [f"# >>> {TOOLBOX_MARK}：中间件配置头文件与宏", *post, f"# <<< {TOOLBOX_MARK}", ""]
        text = text[:end] + "\n" + "\n".join(block) + text[end:]
    cmake_path.write_text(text.replace("\n", newline), encoding="utf-8", errors="surrogateescape", newline="")
    return changes


def _main_c(middleware: set[str]) -> str:
    if "freertos" in middleware:
        return (
            '#include <stdio.h>\n#include "board.h"\n#include "FreeRTOS.h"\n#include "task.h"\n\n'
            "static void app_task(void *arg)\n{\n    (void)arg;\n    for (;;) {\n"
            '        printf("hello from %s\\n", BOARD_NAME);\n        vTaskDelay(1000);\n    }\n}\n\n'
            "int main(void)\n{\n    board_init();\n"
            '    xTaskCreate(app_task, "app", configMINIMAL_STACK_SIZE + 256U, NULL, configMAX_PRIORITIES - 5U, NULL);\n'
            "    vTaskStartScheduler();\n    for (;;) {\n    }\n    return 0;\n}\n"
        )
    return (
        '#include <stdio.h>\n#include "board.h"\n\n'
        "int main(void)\n{\n    board_init();\n"
        '    printf("hello from %s\\n", BOARD_NAME);\n    while (1) {\n    }\n    return 0;\n}\n'
    )


def _install_middleware_headers(proj: Path, sdk_base: Path, middleware: Iterable[str]) -> tuple[bool, list[str]]:
    need_inc = False
    notes: list[str] = []
    for key in middleware:
        mw = MIDDLEWARES[key]
        if not mw.config_header:
            continue
        if any(p.name == mw.config_header for p in proj.rglob(mw.config_header) if "build" not in p.parts):
            continue
        src = sdk_base / mw.header_src
        if not src.is_file():
            raise FileNotFoundError(f"SDK 中找不到 {mw.header_src}，无法启用 {mw.title}")
        (proj / "inc").mkdir(exist_ok=True)
        shutil.copy2(src, proj / "inc" / mw.config_header)
        need_inc = True
        notes.append(f"已复制 inc/{mw.config_header}")
    return need_inc, notes


# ----------------------------------------------------------------------
# 战队模板
# ----------------------------------------------------------------------
_PATH_ARG_RE = re.compile(r'^\s*(sdk_\w+|add_subdirectory)\s*\(([^)]*)\)', re.M)


def _template_refs(template_dir: Path) -> list[str]:
    """模板 CMakeLists.txt 中以 ../ 开头的路径参数（注释行与 IAR/SES 专用命令除外）。"""
    text = (template_dir / "CMakeLists.txt").read_text(encoding="utf-8", errors="ignore")
    refs: list[str] = []
    for m in _PATH_ARG_RE.finditer(text):
        cmd = m.group(1).lower()
        if cmd.startswith(("sdk_iar_", "sdk_ses_")):
            continue
        for tok in m.group(2).split():
            tok = tok.strip('"').replace("${CMAKE_CURRENT_SOURCE_DIR}/", "")
            if tok.startswith("../"):
                refs.append(tok)
    return refs


@dataclass
class TemplatePlan:
    template_dir: Path
    sibling_sources: dict[str, Path]  # ../xxx 顶层目录名 → 来源目录
    missing: dict[str, list[str]] = field(default_factory=dict)  # 顶层目录名 → 缺失的引用
    warnings: list[str] = field(default_factory=list)


def _git(args: list[str], cwd: Path) -> str:
    from core.proc import run_process

    r = run_process(["git", *args], timeout=15, cwd=str(cwd))
    return r.stdout.strip() if r.returncode == 0 else ""


def _expected_submodule_commits(repo_root: Path) -> dict[str, str]:
    """模板仓库记录的子模块版本：目录名 → commit。"""
    if not (repo_root / ".gitmodules").is_file():
        return {}
    out: dict[str, str] = {}
    for line in _git(["ls-tree", "HEAD"], repo_root).splitlines():
        m = re.match(r"160000 commit ([0-9a-f]{40})\t(.+)$", line)
        if m:
            out[m.group(2).strip()] = m.group(1)
    return out


def _dir_commit(d: Path) -> str:
    return _git(["rev-parse", "HEAD"], d) if (d / ".git").exists() else ""


def plan_team_template(template_dir: Path | str, lib_dirs: Iterable[Path | str] = ()) -> TemplatePlan:
    """找齐模板引用的 ../robofusionlib 等兄弟目录。

    候选位置：模板旁边，以及「战队库目录」里的每个仓库。模板仓库用 git 子模块记录了库的版本时，
    优先选 commit 完全一致的副本（版本不同的库常常编不过）；git 子模块没拉取时目录是空的，算缺失。
    """
    t = Path(template_dir).resolve()
    if not (t / "CMakeLists.txt").is_file():
        raise ValueError(f"{t} 下没有 CMakeLists.txt，不是 CMake 形态的战队模板（SES 工程请先用 start_gui 或手写 CMakeLists）")
    by_top: dict[str, list[str]] = {}
    for r in _template_refs(t):
        parts = [p for p in r.split("/") if p]
        if len(parts) < 2 or parts[0] != ".." or parts[1] == "..":
            continue  # 只处理 ../<兄弟目录>/... 这一层
        by_top.setdefault(parts[1], []).append("/".join(parts[2:]))
    plan = TemplatePlan(t, {})
    expected = _expected_submodule_commits(t.parent)
    cands = [t.parent, *[Path(x) for x in lib_dirs if str(x).strip()]]
    for top, subs in by_top.items():
        complete: list[Path] = []
        best_missing: list[str] = subs
        for c in cands:
            d = c / top
            if not d.is_dir():
                continue
            miss = [s for s in subs if s and not (d / s).exists()]
            if not miss:
                complete.append(d)
            elif len(miss) < len(best_missing):
                best_missing = miss
        if not complete:
            plan.missing[top] = [f"../{top}/{s}" for s in best_missing[:6]]
            continue
        want = expected.get(top, "")
        pick = complete[0]
        if want:
            exact = next((d for d in complete if _dir_commit(d) == want), None)
            if exact is not None:
                pick = exact
            else:
                have = _dir_commit(pick)[:7] or "未知"
                plan.warnings.append(f"{top}：模板要求子模块版本 {want[:7]}，找到的副本是 {have}（{pick}），版本不同可能编不过")
        plan.sibling_sources[top] = pick
    text = (t / "CMakeLists.txt").read_text(encoding="utf-8", errors="ignore")
    if re.search(r"^\s*set\s*\(\s*CONFIG_HPM_MATH_DSP\s+1", text, re.M):
        plan.warnings.append(
            "模板启用了 CONFIG_HPM_MATH_DSP：hpm_math 的硬件 DSP 库只支持 Andes 工具链（SES），"
            "VS Code 里用的 GNU riscv32 工具链会链接失败（找不到 -ldsp / 架构不兼容）。这需要在战队代码里决定改用软件实现或继续用 SES 编译"
        )
    return plan


def _copy_tree(src: Path, dst: Path) -> None:
    def ignore(d: str, names: list[str]) -> set[str]:
        return {n for n in names if n in _SKIP_COPY or _BUILD_DIR_RE.match(n)}

    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------
@dataclass
class NewProjectResult:
    project_dir: Path
    repo_dir: Path  # 工程所在的最外层目录（模板工程为仓库根）
    board: HpmBoard
    notes: list[str]
    build_type: str = ""  # 来源工程自带的编译类型（SES 工程按链接脚本换算），为空表示用界面上的选择
    probe_cfg: str = ""  # 来源工程使用的下载器脚本（如 probes/cmsis_dap.cfg）
    secondary_core_dir: Optional[Path] = None  # 双核工程的 core1 子工程


def find_ses_main_project(path: Path | str) -> Optional[Path]:
    """目录（或 .emProject 文件）里的 SES 主核工程；目录里有 CMakeLists.txt 时返回 None（按 CMake 模板处理）。"""
    p = Path(path)
    if p.is_file() and p.suffix.lower() == ".emproject":
        return p
    if not p.is_dir() or (p / "CMakeLists.txt").is_file():
        return None
    from core.hpm_ses_convert import ses_config_attrs

    emps = sorted(p.glob("*.emProject"))
    mains = [e for e in emps if "ram_core1" not in (ses_config_attrs(e, "Debug").get("link_linker_script_file") or "")]
    return (mains or emps or [None])[0]


def create_project(
    sdk_base: Path | str,
    board: HpmBoard,
    dest_parent: Path | str,
    name: str,
    source: str = "blank",  # "blank" | "sample" | "template"
    sample: Optional[HpmSample] = None,
    template_dir: Optional[Path | str] = None,
    lib_dirs: Iterable[Path | str] = (),
    middleware: Iterable[str] = (),
    ses_config: str = "Debug",
) -> NewProjectResult:
    sdk = Path(sdk_base)
    name = validate_project_name(name)
    mw = [m for m in middleware if m in MIDDLEWARES]
    dest_parent = Path(dest_parent)
    repo = dest_parent / name
    if repo.exists() and any(repo.iterdir()):
        raise FileExistsError(f"目标目录已存在且不为空：{repo}")
    notes: list[str] = []

    ses_emp = find_ses_main_project(template_dir) if source == "template" and template_dir is not None else None
    result_bt, result_probe = "", ""
    c1 = None
    if ses_emp is not None:
        from core.hpm_ses_convert import convert_ses_project, plan_ses_project

        plan_s = plan_ses_project(ses_emp, sdk, ses_config)
        tmp = repo.with_name(repo.name + ".creating")
        if tmp.exists():
            shutil.rmtree(tmp)
        try:
            proj_tmp, conv = convert_ses_project(plan_s, tmp)
            if repo.exists():
                repo.rmdir()
            os.replace(tmp, repo)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        proj = repo / proj_tmp.relative_to(tmp)
        notes += [f"已把 SES 工程 {ses_emp.name}（{ses_config}）转换为 CMake 工程", *conv, *[f"[注意] {w}" for w in plan_s.warnings]]
        result_bt = plan_s.core0.build_type
        c1 = next((d for d in (proj / "core1", proj / "core1_cmake") if (d / "CMakeLists.txt").is_file()), None) if plan_s.core1 else None
        m = re.search(r"probes[/\\](\w+)\.cfg", plan_s.core0.info.openocd_cmdline or "")
        result_probe = f"probes/{m.group(1)}.cfg" if m else ""
        vend = set(plan_s.vendor)
        dropped = [k for k in mw if (k == "cherryusb_cdc" and "middleware/cherryusb" in vend) or (k == "hpm_math" and "middleware/hpm_math" in vend)]
        if dropped:
            mw = [k for k in mw if k not in dropped]
            notes.append("已沿用工程自带版本，未再启用：" + "、".join(MIDDLEWARES[k].title for k in dropped))
        if plan_s.board_dir is not None and board.custom:
            same = all(
                (plan_s.board_dir / f).is_file() and (Path(board.board_dir) / f).is_file()
                and (plan_s.board_dir / f).read_bytes().replace(b"\r\n", b"\n") == (Path(board.board_dir) / f).read_bytes().replace(b"\r\n", b"\n")
                for f in ("pinmux.h", "board.h")
            )
            if not same:
                notes.append(f"[注意] 所选板卡方案 {board.name} 与 SES 工程原来编译的 {plan_s.board_dir.name} 内容不同，引脚以所选方案为准")
    elif source == "template":
        if template_dir is None:
            raise ValueError("请选择战队模板工程目录")
        plan = plan_team_template(template_dir, lib_dirs)
        if plan.missing:
            lines = [f"{k}：{', '.join(v)}" for k, v in plan.missing.items()]
            raise FileNotFoundError(
                "模板引用的战队库找不到或不完整（git 子模块未拉取时目录是空的）：\n  " + "\n  ".join(lines)
                + "\n\n请在模板仓库执行 git submodule update --init，或在「战队库目录」里选一个包含这些库的仓库。"
            )
        tmp = repo.with_name(repo.name + ".creating")
        if tmp.exists():
            shutil.rmtree(tmp)
        try:
            _copy_tree(plan.template_dir, tmp / plan.template_dir.name)
            for top, src in plan.sibling_sources.items():
                _copy_tree(src, tmp / top)
                notes.append(f"已复制 ../{top}（来自 {src}）")
            notes += [f"[注意] {w}" for w in plan.warnings]
            if repo.exists():
                repo.rmdir()
            os.replace(tmp, repo)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        proj = repo / plan.template_dir.name
    elif source == "sample":
        if sample is None:
            raise ValueError("请选择 SDK 例程")
        proj = create_hpm_project(sdk, dest_parent, name, sample)
    else:
        proj = create_hpm_project(sdk, dest_parent, name, None)
        (proj / "src" / "main.c").write_text(_main_c(set(mw)), encoding="utf-8", newline="\n")

    # 板卡：复制进工程 boards/<板卡>/（SDK 评估板不复制，直接用 SDK 里的）
    if board.custom:
        dst = proj / "boards" / board.name
        if not dst.exists():
            _copy_tree(Path(board.board_dir), dst)
            (dst / ".toolbox_board.json").unlink(missing_ok=True)
        notes.append(f"板卡 {board.name} 已复制到工程 boards/{board.name}/，可随工程提交 Git")
        project_board = _board_in_dir(dst, custom=True) or board
    else:
        project_board = board

    need_inc, hdr_notes = _install_middleware_headers(proj, sdk, mw)
    notes += hdr_notes
    notes += patch_project_cmake(proj / "CMakeLists.txt", project_board.name, mw, need_inc)
    for key in mw:
        if MIDDLEWARES[key].note:
            notes.append(f"{MIDDLEWARES[key].title}：{MIDDLEWARES[key].note}")
    return NewProjectResult(proj, repo, project_board, notes, result_bt, result_probe, c1)


__all__ = [
    "find_ses_main_project",
    "MIDDLEWARES",
    "Middleware",
    "NewProjectResult",
    "TemplatePlan",
    "create_project",
    "patch_project_cmake",
    "plan_team_template",
]
