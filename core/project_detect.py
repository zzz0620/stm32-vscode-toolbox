"""一键识别工程：拖进任意文件夹（或工程文件），判断它是哪种工程、该去哪个页面处理。

识别顺序（同一目录可能同时有多种文件，按「最可能是用户想处理的」排序）：
1. hpm_sdk CMake 工程：CMakeLists.txt 里有 ``find_package(hpm-sdk``；
2. 老 SES 工程：目录里有 ``*.emProject``（且没有 CMakeLists.txt）；
3. STM32 CubeMX CMake 工程：CMakeLists.txt + ``cmake/stm32cubemx`` 或 ``*.ioc`` / ``STM32*.ld``；
4. 旧 Keil 工程：``*.uvprojx``（常见在 MDK-ARM/ 子目录）；
5. 其它：只有固件（.elf/.hex/.bin）时建议去「烧录与调试」。

只读，不改任何文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# 页面路由键（ui.main_window 按它跳转到对应页面与子页）
ROUTE_STM32_CMAKE = "stm32_cmake"
ROUTE_STM32_KEIL = "stm32_keil"
ROUTE_HPM_CMAKE = "hpm_cmake"
ROUTE_HPM_SES = "hpm_ses"
ROUTE_FLASH = "flash"

KIND_TITLES = {
    ROUTE_HPM_CMAKE: "先楫 HPM CMake 工程（hpm_sdk）",
    ROUTE_HPM_SES: "老 SEGGER Embedded Studio 工程（.emProject）",
    ROUTE_STM32_CMAKE: "STM32 CubeMX CMake 工程",
    ROUTE_STM32_KEIL: "旧 Keil MDK 工程（.uvprojx）",
    ROUTE_FLASH: "固件文件",
}

_FIRMWARE_EXT = (".elf", ".hex", ".bin")
_SKIP = {".git", "build", "Output", ".vscode", ".cache", "node_modules", "Drivers", "Middlewares"}


@dataclass
class DetectedProject:
    route: str  # ROUTE_*
    path: str  # 交给目标页面的路径（工程目录或工程文件）
    title: str
    details: list[str] = field(default_factory=list)
    alternatives: list[tuple[str, str]] = field(default_factory=list)  # 其它也能处理的 (route, path)


def _read(p: Path, limit: int = 200_000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def _is_hpm_cmake(d: Path) -> bool:
    cm = d / "CMakeLists.txt"
    return cm.is_file() and re.search(r"find_package\s*\(\s*hpm-sdk", _read(cm), re.I) is not None


def _is_stm32_cmake(d: Path) -> bool:
    cm = d / "CMakeLists.txt"
    if not cm.is_file():
        return False
    if (d / "cmake" / "stm32cubemx" / "CMakeLists.txt").is_file() or any(d.glob("*.ioc")):
        return True
    if any(d.glob("STM32*.ld")):
        return True
    return "arm-none-eabi" in _read(cm).lower() or "stm32" in _read(cm).lower()


def _find_files(root: Path, pattern: str, max_depth: int = 2) -> list[Path]:
    out: list[Path] = []
    frontier = [root]
    for _ in range(max_depth + 1):
        nxt: list[Path] = []
        for d in frontier:
            try:
                out += sorted(d.glob(pattern))
                nxt += [c for c in sorted(d.iterdir()) if c.is_dir() and c.name not in _SKIP and not c.name.startswith(".")]
            except OSError:
                continue
        frontier = nxt
    return out


def _chip_hint(d: Path) -> str:
    try:
        from core.cmake_ops import detect_project_name_and_chip

        return detect_project_name_and_chip(d)[1]
    except Exception:  # noqa: BLE001
        return ""


def detect_project(path: Path | str) -> Optional[DetectedProject]:
    """识别 path 是哪种工程；认不出时返回 None。"""
    p = Path(path)
    if not p.exists():
        return None
    if p.is_file():
        suf = p.suffix.lower()
        if suf == ".emproject":
            return DetectedProject(ROUTE_HPM_SES, str(p), KIND_TITLES[ROUTE_HPM_SES], [f"工程文件：{p.name}"])
        if suf == ".uvprojx":
            return DetectedProject(ROUTE_STM32_KEIL, str(p), KIND_TITLES[ROUTE_STM32_KEIL], [f"工程文件：{p.name}"])
        if suf in _FIRMWARE_EXT:
            return DetectedProject(ROUTE_FLASH, str(p), KIND_TITLES[ROUTE_FLASH], [f"固件：{p.name}（{p.stat().st_size // 1024} KB）"])
        if p.name == "CMakeLists.txt":
            p = p.parent
        else:
            p = p.parent
    d = p
    found: list[DetectedProject] = []

    if _is_hpm_cmake(d):
        details = []
        boards = d / "boards"
        if boards.is_dir():
            own = [b.name for b in boards.iterdir() if (b / f"{b.name}.yaml").is_file()]
            if own:
                details.append("工程自带板卡：" + "、".join(own))
        if (d / ".vscode" / "tasks.json").is_file():
            details.append("已有 .vscode/tasks.json（再生成会合并，保留你自己的任务）")
        found.append(DetectedProject(ROUTE_HPM_CMAKE, str(d), KIND_TITLES[ROUTE_HPM_CMAKE], details))

    if not (d / "CMakeLists.txt").is_file():
        emps = sorted(d.glob("*.emProject"))
        if emps:
            from core.hpm.ses import find_ses_main_project

            main = find_ses_main_project(d) or emps[0]
            details = [f"主工程：{main.name}"] + ([f"共 {len(emps)} 个 .emProject（双核工程）"] if len(emps) > 1 else [])
            details.append("可以接管（继续用 emBuild 编译，VS Code 写代码），也可以在 HPM 页「复刻」转换为 CMake 工程")
            found.append(DetectedProject(ROUTE_HPM_SES, str(main), KIND_TITLES[ROUTE_HPM_SES], details))

    if not found and _is_stm32_cmake(d):
        chip = _chip_hint(d)
        details = [f"芯片：{chip}"] if chip else []
        if (d / "CMakePresets.json").is_file():
            details.append("有 CMakePresets.json")
        found.append(DetectedProject(ROUTE_STM32_CMAKE, str(d), KIND_TITLES[ROUTE_STM32_CMAKE], details))

    uvs = _find_files(d, "*.uvprojx", max_depth=2)
    if uvs:
        found.append(DetectedProject(ROUTE_STM32_KEIL, str(uvs[0]), KIND_TITLES[ROUTE_STM32_KEIL], [f"工程文件：{uvs[0].relative_to(d) if uvs[0].is_relative_to(d) else uvs[0]}"]))

    if not found:
        fws = [f for ext in _FIRMWARE_EXT for f in _find_files(d, f"*{ext}", max_depth=3)]
        if fws:
            fw = max(fws, key=lambda f: f.stat().st_mtime)
            return DetectedProject(ROUTE_FLASH, str(fw), KIND_TITLES[ROUTE_FLASH], [f"最新固件：{fw.name}"])
        return None

    best = found[0]
    best.alternatives = [(x.route, x.path) for x in found[1:]]
    return best


__all__ = [
    "KIND_TITLES",
    "ROUTE_FLASH",
    "ROUTE_HPM_CMAKE",
    "ROUTE_HPM_SES",
    "ROUTE_STM32_CMAKE",
    "ROUTE_STM32_KEIL",
    "DetectedProject",
    "detect_project",
]
