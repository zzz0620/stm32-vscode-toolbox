"""一键试编 + clangd --check 零红线验收（兼容 CMake 与 SES 工程，可取消）。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.cmake_ops import iter_project_files, read_build_presets
from core.proc import CancelToken, TaskCancelled, check_cancel, run_process
from core.vscode_workspace import QUERY_DRIVER

LogCallback = Callable[[str], None]


@dataclass
class ProjectVerifyResult:
    ok: bool
    build_mode: str  # "cmake" | "ses" | "none"
    build_ok: bool
    build_rc: int
    build_summary: str
    build_output: str
    clangd_ok: bool
    clangd_checked_files: list[str] = field(default_factory=list)
    clangd_error_count: int = 0
    clangd_output: str = ""


def _first_error_line(output: str) -> str:
    for ln in output.splitlines():
        low = ln.lower()
        if "error:" in low or "error " in low[:8] or "failed" in low:
            return ln.strip()
    return ""


def _cmake_build_steps(proj: Path, preset_hint: str) -> list[list[str]]:
    names, mapping = read_build_presets(proj)
    if names:
        preset = preset_hint if preset_hint in names else next((n for n in names if n.lower() == "debug"), names[0])
        steps: list[list[str]] = []
        if not any((proj / "build").glob("**/CMakeCache.txt")):
            steps.append(["cmake", "--preset", mapping.get(preset, preset)])
        steps.append(["cmake", "--build", "--preset", preset])
        return steps
    for cand in ("build/Debug", "build"):
        if (proj / cand / "CMakeCache.txt").is_file():
            return [["cmake", "--build", cand]]
    return [["cmake", "-S", ".", "-B", "build/Debug", "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Debug"], ["cmake", "--build", "build/Debug"]]


def verify_project_build_and_clangd(
    project_dir: Path | str,
    clangd_path: str = "",
    sample_files: Optional[list[str]] = None,
    emproject_path: str = "",
    ses_embuild_path: str = "",
    cmake_preset: str = "Debug",
    extra_path_dirs: Optional[list[str]] = None,
    timeout: float = 600.0,
    log_cb: Optional[LogCallback] = None,
    cancel: Optional[CancelToken] = None,
) -> ProjectVerifyResult:
    """后台试编工程并抽检 clangd 红线（不会修改任何源码）。"""
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        return ProjectVerifyResult(False, "none", False, -1, f"工程目录不存在：{proj}", "", False)

    run_env = os.environ.copy()
    if extra_path_dirs:
        valid = [str(Path(d)) for d in dict.fromkeys(extra_path_dirs) if d and Path(d).is_dir()]
        if valid:
            run_env["PATH"] = os.pathsep.join(valid) + os.pathsep + run_env.get("PATH", "")

    build_mode = "none"
    steps: list[list[str]] = []
    if emproject_path and Path(emproject_path).is_file():
        build_mode = "ses"
        embuild = ses_embuild_path if ses_embuild_path and Path(ses_embuild_path).is_file() else "emBuild.exe"
        steps = [[embuild, "-config", cmake_preset or "Debug", Path(emproject_path).name]]
        proj = Path(emproject_path).resolve().parent
    elif (proj / "CMakeLists.txt").is_file():
        build_mode = "cmake"
        steps = _cmake_build_steps(proj, cmake_preset)

    build_ok = False
    build_rc = -1
    outputs: list[str] = []
    build_summary = "未检测到可执行的构建工程（缺少 CMakeLists.txt 或 .emProject）。"
    for cmd in steps:
        check_cancel(cancel)
        if log_cb:
            log_cb("执行：" + " ".join(cmd))
        res = run_process(cmd, timeout=timeout, cancel=cancel, cwd=str(proj), env=run_env)
        build_rc = res.returncode
        outputs.append(res.combined)
        if res.timed_out:
            build_summary = f"[{build_mode.upper()}] 编译超时（>{timeout}s）。"
            break
        if res.returncode == -2:
            build_summary = f"[{build_mode.upper()}] 无法启动 {cmd[0]}：{res.stderr}（请确认已安装并已加入 PATH）"
            break
        if res.returncode != 0:
            first = _first_error_line(res.combined)
            build_summary = f"[{build_mode.upper()}] {' '.join(cmd[:3])} 失败（退出码 {res.returncode}）{('：' + first) if first else ''}"
            break
    else:
        if steps:
            build_ok = True
            build_summary = f"[{build_mode.upper()}] 编译通过（退出码 0）。"
    build_out = "\n".join(o for o in outputs if o)

    targets: list[Path] = []
    if sample_files:
        for sf in sample_files:
            cand = Path(sf) if Path(sf).is_absolute() else (proj / sf)
            if cand.is_file():
                targets.append(cand.resolve())
    else:
        for rel in ("Core/Src/main.c", "Src/main.c", "app/core0/main.c", "src/main.c", "main.c"):
            if (proj / rel).is_file():
                targets.append((proj / rel).resolve())
                break
        if not targets:
            for c_file in iter_project_files(proj, (".c",), ("drivers", "middlewares", "sdk_support", "output")):
                targets.append(c_file.resolve())
                break

    clangd_exe = clangd_path if (clangd_path and Path(clangd_path).is_file()) else "clangd"
    clangd_err_total = 0
    logs: list[str] = []
    checked: list[str] = []
    clangd_ok = False
    if targets:
        all_passed = True
        for tf in targets[:3]:
            check_cancel(cancel)
            try:
                rel_lbl = tf.relative_to(proj).as_posix()
            except ValueError:
                rel_lbl = tf.name
            checked.append(rel_lbl)
            res = run_process([clangd_exe, QUERY_DRIVER, f"--check={tf.as_posix()}"], timeout=120.0, cancel=cancel, cwd=str(proj), env=run_env)
            raw = res.combined
            m = re.search(r"All checks completed,\s*(\d+)\s*errors?", raw)
            if m:
                n = int(m.group(1))
                clangd_err_total += n
                logs.append(f"[{rel_lbl}] All checks completed, {n} errors")
                if n:
                    all_passed = False
                    logs.extend([ln for ln in raw.splitlines() if ln.startswith("E[")][:5])
            else:
                all_passed = False
                reason = "无法启动 clangd" if res.returncode == -2 else f"退出码 {res.returncode}"
                logs.append(f"[{rel_lbl}] clangd 未返回标准完成行（{reason}）")
        clangd_ok = all_passed and clangd_err_total == 0
    else:
        logs.append("未找到可抽检的 .c 源文件。")

    return ProjectVerifyResult(
        ok=build_ok and clangd_ok,
        build_mode=build_mode,
        build_ok=build_ok,
        build_rc=build_rc,
        build_summary=build_summary,
        build_output=build_out,
        clangd_ok=clangd_ok,
        clangd_checked_files=checked,
        clangd_error_count=clangd_err_total,
        clangd_output="\n".join(logs),
    )


def format_verify_message(res: ProjectVerifyResult, build_title: str) -> str:
    """试编 + clangd 验收结果的展示文本（STM32 / HPM / SES 页面共用）。"""
    files = ", ".join(res.clangd_checked_files) or "无"
    tag = "全部通过" if res.ok else "存在未通过项"
    clangd_txt = "0 errors（零红线）" if res.clangd_ok else f"{res.clangd_error_count} 个错误"
    return f"验收结果：{tag}\n\n1. {build_title}：{res.build_summary}\n2. clangd 抽检（{files}）：{clangd_txt}\n\nclangd 详情：\n{res.clangd_output}"


__all__ = ["ProjectVerifyResult", "format_verify_message", "verify_project_build_and_clangd", "TaskCancelled"]
