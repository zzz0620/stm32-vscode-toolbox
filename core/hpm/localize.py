"""把工程用到的 hpm_sdk 文件复制进工程（官方 hpm_sdk/scripts/localize_sdk.py）。

复制后工程目录里多一个 ``hpm_sdk_localized_for_<板卡>/``，CMakeLists.txt 在 find_package 之前把
HPM_SDK_BASE 指向它（原文件备份为 CMakeLists.txt.localized.bak，官方脚本 ``--unlocalize`` 可还原）。
工程拷到没有装同版本 SDK 的电脑上也能编译（仍需要 sdk_env 的工具链 / CMake / Ninja）。

官方脚本按 CMake 文件 API 复制，hpm_sdk/middleware/CMakeLists.txt 无条件 add_subdirectory 了
eclipse_threadx 与 wifi，导致这两个目录（约 120 MB）整份被复制。这里复制完后把没有任何文件参与编译的
middleware 子目录裁剪到只剩 CMakeLists.txt，再重新配置一次确认可用。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.proc import CancelToken, run_process

LOCALIZED_PREFIX = "hpm_sdk_localized_for_"


@dataclass
class LocalizeResult:
    sdk_dir: Optional[Path]
    size_mb: float = 0.0
    pruned_mb: float = 0.0
    notes: list[str] = field(default_factory=list)


def _env(sdk) -> dict[str, str]:
    root = Path(sdk.root_dir) / "tools"
    extra = [root / "python3", root / "ninja", root / "cmake" / "bin"]
    env = dict(os.environ)
    env["HPM_SDK_BASE"] = sdk.hpm_sdk_base
    env["GNURISCV_TOOLCHAIN_PATH"] = sdk.toolchain_dir
    env["PATH"] = ";".join(str(d) for d in extra if d.is_dir()) + ";" + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _python(sdk) -> str:
    p = Path(sdk.root_dir) / "tools" / "python3" / "python.exe"
    return str(p) if p.is_file() else "python"


def _dir_size(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())


def is_localized(project_dir: Path | str) -> Optional[Path]:
    p = Path(project_dir)
    return next((d for d in p.glob(LOCALIZED_PREFIX + "*") if d.is_dir()), None)


def _used_paths(build_dir: Path) -> set[str]:
    """compile_commands.json 里出现过的所有路径（源文件与 -I 目录），统一成小写正斜杠。"""
    cc = build_dir / "compile_commands.json"
    out: set[str] = set()
    if not cc.is_file():
        return out
    for e in json.loads(cc.read_text(encoding="utf-8", errors="ignore")):
        text = (e.get("command") or " ".join(e.get("arguments") or [])) + " " + (e.get("file") or "")
        for tok in re.split(r'\s+|"', text):
            tok = tok[2:] if tok.startswith(("-I", "-include")) else tok
            if "/" in tok or "\\" in tok:
                out.add(tok.replace("\\", "/").lower())
    return out


def _prune_unused_middleware(loc: Path, build_dir: Path) -> int:
    """middleware/<x> 里没有任何源文件 / 头文件目录被编译用到的，只留 CMakeLists.txt。返回裁掉的字节数。"""
    mw = loc / "middleware"
    if not mw.is_dir():
        return 0
    used = _used_paths(build_dir)
    if not used:
        return 0
    freed = 0
    for d in sorted(mw.iterdir()):
        if not d.is_dir():
            continue
        key = d.as_posix().lower() + "/"
        if any(u.startswith(key) or u == key[:-1] for u in used):
            continue
        for f in list(d.rglob("*")):
            if f.is_file() and f.name != "CMakeLists.txt":
                freed += f.stat().st_size
                f.unlink()
        for sub in sorted((x for x in d.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
            try:
                sub.rmdir()  # 只删空目录，留下 CMakeLists.txt 所在的层级
            except OSError:
                pass
    return freed


def localize_project(
    project_dir: Path | str,
    sdk,
    board_name: str,
    build_type: str = "flash_xip",
    secondary_core_dir: Optional[Path | str] = None,
    cancel: Optional[CancelToken] = None,
) -> LocalizeResult:
    """调用官方 localize_sdk.py 并裁剪；失败抛 RuntimeError（工程保持原样）。"""
    proj = Path(project_dir)
    if is_localized(proj) is not None:
        raise RuntimeError(f"{proj.name} 已经复制过 SDK（{is_localized(proj).name}）")
    if secondary_core_dir is not None:
        raise RuntimeError("双核工程暂不支持把 SDK 复制进工程（官方脚本只处理 app.yaml 里的 linked_project）")
    script = Path(sdk.hpm_sdk_base) / "scripts" / "localize_sdk.py"
    if not script.is_file():
        raise RuntimeError(f"所选 SDK 没有 {script.name}（需要 hpm_sdk 1.6 及以上）")
    env = _env(sdk)
    bld = proj / "build"
    had_build = bld.exists()
    bld.mkdir(parents=True, exist_ok=True)  # 官方脚本要求构建目录已存在
    cmake_bak = proj / "CMakeLists.txt.localized.bak"
    r = run_process(
        [_python(sdk), str(script), "--src", str(proj), "--bld", str(bld), "--dst", str(proj),
         "--sdk", sdk.hpm_sdk_base, "--brd", board_name, "--gnt", "Ninja", "-f"],
        timeout=600, cancel=cancel, cwd=str(proj), env=env,
    )
    loc = is_localized(proj)
    if r.returncode != 0 or loc is None or not cmake_bak.is_file():
        # 还原：删掉半成品，恢复 CMakeLists.txt
        if loc is not None:
            shutil.rmtree(loc, ignore_errors=True)
        if cmake_bak.is_file():
            os.replace(cmake_bak, proj / "CMakeLists.txt")
        if not had_build:
            shutil.rmtree(bld, ignore_errors=True)
        tail = "\n".join((r.stdout + "\n" + r.stderr).strip().splitlines()[-12:])
        raise RuntimeError(f"官方 localize_sdk.py 失败（返回 {r.returncode}）：\n{tail}")

    res = LocalizeResult(loc)
    res.pruned_mb = _prune_unused_middleware(loc, bld) / 1e6
    res.size_mb = _dir_size(loc) / 1e6
    # 官方脚本最后按默认编译类型配置过 build/：删掉，VS Code 第一次编译时按所选编译类型重新配置
    shutil.rmtree(bld, ignore_errors=True)

    # 验证：不设 HPM_SDK_BASE 指向原 SDK 也能配置
    env2 = dict(env)
    env2["HPM_SDK_BASE"] = str(proj / "__no_sdk__")
    chk = proj / "build_localize_check"
    v = run_process(
        ["cmake", "-G", "Ninja", f"-DBOARD={board_name}", f"-DHPM_BUILD_TYPE={build_type}", "-B", str(chk), "-S", str(proj)],
        timeout=300, cancel=cancel, cwd=str(proj), env=env2,
    )
    shutil.rmtree(chk, ignore_errors=True)
    if v.returncode != 0:
        tail = "\n".join((v.stdout + "\n" + v.stderr).strip().splitlines()[-10:])
        res.notes.append(f"[注意] 复制后的 SDK 配置失败，工程暂时仍可通过官方脚本 --unlocalize 还原：\n{tail}")
    res.notes.append(
        f"已把用到的 hpm_sdk 文件复制进工程 {loc.name}/（{res.size_mb:.1f} MB"
        + (f"，裁掉未使用的中间件 {res.pruned_mb:.0f} MB" if res.pruned_mb >= 1 else "")
        + "）。CMakeLists.txt 已改为使用这份副本（原文件备份为 CMakeLists.txt.localized.bak）"
    )
    res.notes.append(
        "以后要启用新的中间件（FreeRTOS、CherryUSB 等）需要重新复制：先运行 hpm_sdk/scripts/localize_sdk.py --src . --unlocalize 还原，再在工具箱里重新复制"
    )
    return res


__all__ = ["LOCALIZED_PREFIX", "LocalizeResult", "is_localized", "localize_project"]
