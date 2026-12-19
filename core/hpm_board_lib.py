"""先楫板卡方案库：把战队板卡目录（pinmux.c / board.c / board.h ...）整理成 hpm_sdk 可识别的自定义板卡。

板卡方案 = 一个自定义板卡目录：<名字>/<名字>.yaml、<名字>.cfg、CMakeLists.txt、board.c/h、pinmux.c/h、可选 .hpmpc。
- 存放在 %LOCALAPPDATA%\\STM32_VSCode_Toolbox\\hpm_boards（只在本机，不上传）；
- 新建工程时整份复制进工程的 boards/<名字>/，工程自带板卡，提交 Git 后队友直接可用；
- 老 SES 工程的 sdk_support/boards/<板卡> 没有 yaml / cfg，导入时按芯片从 SDK 评估板补齐。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.hpm_board import HpmBoard, _board_in_dir, list_hpm_boards, parse_board_yaml
from core.hpm_pinmux import PinmuxResult, generate_pinmux, parse_hpmpc
from core.paths import app_home
from core.textio import write_text_atomic

PINMUX_EXTENSION_ID = "HPMicro.hpm-pinmux-tool"
_BOARD_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_SKIP_SCAN = {".git", "node_modules", "build", "Output", ".cache", "__pycache__", ".vscode", "doc", "docs"}
_BUILD_DIR_RE = re.compile(r".+_(flash|ram)\w*_(debug|release)$", re.I)
_SDK_HEADER_PREFIXES = ("hpm_", "board", "pinmux", "clock", "std", "math", "string", "FreeRTOS", "task", "usb", "assert")


def library_dir() -> Path:
    return app_home() / "hpm_boards"


def validate_board_name(name: str) -> str:
    n = name.strip()
    if not _BOARD_NAME_RE.match(n):
        raise ValueError("板卡名只能包含字母、数字和下划线，且以字母开头（例如 wpie_hpm6750）。")
    return n


def list_library_boards() -> list[HpmBoard]:
    root = library_dir()
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if d.is_dir():
            b = _board_in_dir(d, custom=True)
            if b:
                out.append(b)
    return out


def board_hpmpc(board_dir: Path | str) -> Optional[Path]:
    d = Path(board_dir)
    hits = sorted(d.glob("*.hpmpc"), key=lambda p: (p.name != f"{d.name}.hpmpc", p.name))
    return hits[0] if hits else None


# ----------------------------------------------------------------------
# 发现与导入
# ----------------------------------------------------------------------
@dataclass
class BoardCandidate:
    path: str
    soc: str
    has_yaml: bool
    has_hpmpc: bool
    duplicates: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return Path(self.path).name


def board_source_hash(d: Path | str) -> str:
    """板卡目录内容指纹（pinmux.c/h + board.c/h），用来判断同一块板子是否已经导入过。"""
    h = hashlib.sha1()
    for f in ("pinmux.c", "pinmux.h", "board.c", "board.h"):
        p = Path(d) / f
        if p.is_file():
            h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def find_library_board_by_source(src: Path | str) -> Optional[HpmBoard]:
    """方案库里由同一份板卡文件导入的方案（按导入时记录的内容指纹匹配）。"""
    want = board_source_hash(src)
    for b in list_library_boards():
        if read_board_note(b.board_dir).get("source_hash") == want:
            return b
    return None


def _is_board_dir(d: Path) -> bool:
    return (d / "pinmux.c").is_file() and (d / "board.c").is_file() and (d / "board.h").is_file()


def detect_board_soc(board_dir: Path | str) -> str:
    d = Path(board_dir)
    y = d / f"{d.name}.yaml"
    if y.is_file():
        b = parse_board_yaml(y)
        if b and b.soc:
            return b.soc.upper()
    for y in d.glob("*.yaml"):
        b = parse_board_yaml(y)
        if b and b.soc:
            return b.soc.upper()
    hp = board_hpmpc(d)
    if hp is not None:
        try:
            return parse_hpmpc(hp).soc
        except ValueError:
            pass
    return ""


def looks_like_eval_copy(board_dir: Path | str) -> bool:
    """板卡目录是不是 SDK 评估板的原样副本：目录名（去掉 wpie_ 前缀）形如 hpm6750evk，且 board.h 的 BOARD_NAME 就是它。

    SES 工程的 sdk_support/boards/ 里通常同时放着评估板和战队板，评估板那份并没有被编译。
    """
    d = Path(board_dir)
    src = read_board_note(d).get("source") or ""
    name = (Path(src).name if src else d.name).lower()
    name = name[5:] if name.startswith("wpie_") else name
    return bool(re.fullmatch(r"hpm\w*evk\w*", name)) and _board_h_name(d).lower() == name


def _ses_compiled_boards(sdk_support_boards: Path, cache: dict[Path, Optional[set[str]]]) -> Optional[set[str]]:
    """SES 工程 sdk_support/boards/ 下真正被编译的板卡目录名；不是 SES 工程或解析失败时返回 None（不过滤）。"""
    key = sdk_support_boards.resolve()
    if key in cache:
        return cache[key]
    names: Optional[set[str]] = None
    proj = key.parent.parent
    try:
        emps = sorted(proj.glob("*.emProject"))
    except OSError:
        emps = []
    if emps:
        from core.hpm_support import parse_emproject

        names = set()
        for emp in emps:
            try:
                info = parse_emproject(emp, config_name="Debug")
            except Exception:  # noqa: BLE001
                continue
            for s in info.source_files:
                sp = Path(s)
                if sp.parent.parent.name.lower() == "boards":
                    names.add(sp.parent.name.lower())
    cache[key] = names
    return names


def find_board_dirs(root: Path | str, max_depth: int = 6, sdk_board_names: set[str] | None = None) -> list[BoardCandidate]:
    """在目录树中查找板卡目录（含 pinmux.c + board.c + board.h），内容相同的副本合并为一项。

    不计入：hpm_sdk 自带的评估板（名字与 SDK 板卡相同）、SES 工程 sdk_support/boards/ 里没有被编译的板卡、
    评估板的原样副本（目录名与 board.h 的 BOARD_NAME 都是 hpmXXXXevk）。
    """
    root = Path(root)
    sdk_names = {n.lower() for n in (sdk_board_names or set())}
    found: dict[str, BoardCandidate] = {}
    base_depth = len(root.parts)
    ses_cache: dict[Path, Optional[set[str]]] = {}
    for d, subs, _files in os.walk(root):
        dp = Path(d)
        if len(dp.parts) - base_depth >= max_depth:
            subs[:] = []
        subs[:] = [s for s in subs if s not in _SKIP_SCAN and not _BUILD_DIR_RE.match(s) and s != "hpm_sdk"]
        if not _is_board_dir(dp) or dp.name.lower() in sdk_names:
            continue
        if dp.parent.name.lower() == "boards" and dp.parent.parent.name.lower() == "sdk_support":
            used = _ses_compiled_boards(dp.parent, ses_cache)
            if used is not None and dp.name.lower() not in used:
                continue
        if looks_like_eval_copy(dp):
            continue
        key = board_source_hash(dp)
        if key in found:
            found[key].duplicates.append(str(dp))
            continue
        found[key] = BoardCandidate(
            path=str(dp),
            soc=detect_board_soc(dp),
            has_yaml=(dp / f"{dp.name}.yaml").is_file() or any(dp.glob("*.yaml")),
            has_hpmpc=board_hpmpc(dp) is not None,
        )
    return sorted(found.values(), key=lambda c: c.path)


def _board_h_name(board_dir: Path) -> str:
    h = board_dir / "board.h"
    m = re.search(r'#define\s+BOARD_NAME\s+"([^"]+)"', h.read_text(encoding="utf-8", errors="ignore")) if h.is_file() else None
    return m.group(1).strip() if m else ""


def _sdk_board_for_soc(sdk_base: Path | str, soc: str, hint: str = "") -> Optional[HpmBoard]:
    """找同芯片的评估板作为补齐 yaml / cfg 的参考：board.h 里 BOARD_NAME 指明的评估板优先（Flash / SDRAM 容量一致）。"""
    soc = soc.upper()
    boards = [b for b in list_hpm_boards(sdk_base) if b.soc.upper() == soc]
    hit = next((b for b in boards if hint and b.name.lower() == hint.lower()), None)
    if hit is not None:
        return hit
    # 优先完整评估板（evk2 / evk），其次其它
    boards.sort(key=lambda b: (not b.name.endswith("evk2"), not b.name.endswith("evk"), b.name))
    return boards[0] if boards else None


def _ses_probe_for_board(board_dir: Path) -> str:
    """板卡目录位于 SES 工程的 sdk_support/boards/ 下时，从 .emProject 的 GDB Server 命令行取下载器脚本名。"""
    try:
        proj = board_dir.resolve().parents[2]
    except IndexError:
        return ""
    if board_dir.resolve().parent.name.lower() != "boards" or board_dir.resolve().parents[1].name.lower() != "sdk_support":
        return ""
    for emp in sorted(proj.glob("*.emProject")):
        m = re.search(r"probes[/\\](\w+)\.cfg", emp.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return m.group(1)
    return ""


def _external_includes(board_dir: Path) -> list[str]:
    out = []
    for f in ("board.c", "board.h", "pinmux.c", "pinmux.h"):
        p = board_dir / f
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r'\s*#\s*include\s+"([^"]+)"', line)
            if m and not m.group(1).startswith(_SDK_HEADER_PREFIXES):
                out.append(f"{f}: {m.group(1)}")
    return out


_GUARD_MARK = "toolbox: 战队库头文件，工程里没有时跳过"


def guard_external_includes(board_dir: Path | str) -> list[str]:
    """板卡代码里 #include 的战队库头文件（referee.h 等）改成 __has_include 保护：
    工程带了这些库时照常包含，没带（空白工程）时跳过，不再因为找不到头文件而编译失败。"""
    board_dir = Path(board_dir)
    notes: list[str] = []
    for f in ("board.c", "board.h", "pinmux.c", "pinmux.h"):
        p = board_dir / f
        if not p.is_file():
            continue
        src = p.read_text(encoding="utf-8", errors="surrogateescape")
        nl = "\r\n" if "\r\n" in src else "\n"
        lines = src.replace("\r\n", "\n").split("\n")
        out: list[str] = []
        hit: list[str] = []
        for i, line in enumerate(lines):
            m = re.match(r'\s*#\s*include\s+"([^"]+)"', line)
            prev = out[-1] if out else ""
            if m and not m.group(1).startswith(_SDK_HEADER_PREFIXES) and not (board_dir / m.group(1)).is_file() and _GUARD_MARK not in prev:
                out += [f'#if __has_include("{m.group(1)}") /* {_GUARD_MARK} */', line, "#endif"]
                hit.append(m.group(1))
            else:
                out.append(line)
        if hit:
            p.write_text(nl.join(out), encoding="utf-8", errors="surrogateescape", newline="")
            notes.append(f"{f}：{', '.join(hit)} 改为「有才包含」（__has_include），不带战队库的工程也能编译")
    return notes


# hpm_sdk 改名的符号：(旧名, 新名, 新名所在的头文件)。只在目标 SDK 没有旧名、有新名时替换
_SDK_RENAMES = [
    ("clock_msyn", "clock_synt", "hpm_clock_drv.h"),
]


def _fix_sdk_renames(board_dir: Path, sdk_base: Path | str, soc: str) -> list[str]:
    from core.hpm_board import soc_dir

    sd = soc_dir(sdk_base, soc)
    if sd is None:
        return []
    notes: list[str] = []
    for old, new, header in _SDK_RENAMES:
        h = sd / header
        text_h = h.read_text(encoding="utf-8", errors="ignore") if h.is_file() else ""
        if not text_h or re.search(rf"\b{old}\b", text_h) or not re.search(rf"\b{new}\b", text_h):
            continue
        for f in ("board.c", "board.h", "pinmux.c"):
            p = board_dir / f
            if not p.is_file():
                continue
            src = p.read_text(encoding="utf-8", errors="surrogateescape")
            if re.search(rf"\b{old}\b", src):
                p.write_text(re.sub(rf"\b{old}\b", new, src), encoding="utf-8", errors="surrogateescape", newline="")
                notes.append(f"{f}：{old} 在所选 SDK 中已改名为 {new}，已替换")
    return notes


@dataclass
class ImportResult:
    board: HpmBoard
    notes: list[str]


def import_board_dir(
    src: Path | str,
    sdk_base: Path | str,
    name: str = "",
    soc: str = "",
    dest_root: Optional[Path | str] = None,
    overwrite: bool = False,
) -> ImportResult:
    """把板卡目录复制进板卡方案库，并补齐 hpm_sdk 需要的 <名字>.yaml、<名字>.cfg、CMakeLists.txt。"""
    src = Path(src)
    if not _is_board_dir(src):
        raise ValueError(f"{src} 不是板卡目录（需要 pinmux.c、board.c、board.h）")
    name = validate_board_name(name or src.name)
    soc = (soc or detect_board_soc(src)).upper()
    if not soc:
        raise ValueError(f"无法判断 {src.name} 的芯片型号（目录里没有 yaml 或 .hpmpc），请手动指定芯片")
    dest_root = Path(dest_root) if dest_root else library_dir()
    dest = dest_root / name
    if dest.exists():
        if not overwrite:
            raise FileExistsError(f"板卡方案 {name} 已存在")
        shutil.rmtree(dest)
    notes: list[str] = []
    tmp = dest.with_name(dest.name + ".importing")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("doc", "*.rst", "__pycache__"))
    try:
        ref = _sdk_board_for_soc(sdk_base, soc, _board_h_name(tmp))
        notes += _fix_sdk_renames(tmp, sdk_base, soc)
        # yaml
        own_yaml = next(iter(sorted(tmp.glob("*.yaml"))), None)
        if own_yaml is not None:
            if own_yaml.name != f"{name}.yaml":
                own_yaml.rename(tmp / f"{name}.yaml")
        elif ref is not None:
            shutil.copy2(Path(ref.board_dir) / f"{ref.name}.yaml", tmp / f"{name}.yaml")
            notes.append(f"没有 yaml：已按评估板 {ref.name} 补齐（请核对 on-board-flash / on-board-ram 容量与实际板子一致）")
        else:
            raise ValueError(f"SDK 中没有 {soc} 的评估板，无法补齐 {name}.yaml")
        # cfg
        own_cfg = next(iter(sorted(tmp.glob("*.cfg"))), None)
        if own_cfg is not None:
            if own_cfg.name != f"{name}.cfg":
                own_cfg.rename(tmp / f"{name}.cfg")
        elif ref is not None:
            cfg = Path(sdk_base) / "boards" / "openocd" / "boards" / f"{ref.name}.cfg"
            if cfg.is_file():
                shutil.copy2(cfg, tmp / f"{name}.cfg")
                notes.append(f"没有 OpenOCD 板级 cfg：已复制 {ref.name}.cfg（其中的 Flash 大小按评估板）")
            else:
                notes.append("没有 OpenOCD 板级 cfg，烧录时只加载 soc 脚本")
        # CMakeLists.txt
        if not (tmp / "CMakeLists.txt").is_file():
            srcs = [f for f in ("pinmux.c", "board.c", "clock.c") if (tmp / f).is_file()]
            body = "sdk_compile_definitions_ifdef(BUILD_FOR_SECONDARY_CORE BOARD_RUNNING_CORE=HPM_CORE1)\n\nsdk_inc(.)\n" + "".join(f"sdk_src({f})\n" for f in srcs)
            (tmp / "CMakeLists.txt").write_text(body, encoding="utf-8", newline="\n")
            notes.append("已生成板卡 CMakeLists.txt")
        probe = _ses_probe_for_board(src)
        y = tmp / f"{name}.yaml"
        if probe and y.is_file():
            yt = y.read_text(encoding="utf-8", errors="ignore")
            cur = re.search(r"^(\s*openocd-probe:\s*)(\S+)", yt, re.M)
            if cur and cur.group(2) != probe:
                y.write_text(yt[: cur.start(2)] + probe + yt[cur.end(2):], encoding="utf-8", newline="")
                notes.append(f"下载器按原 SES 工程的调试配置设为 {probe}")
        notes += guard_external_includes(tmp)
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    b = _board_in_dir(dest, custom=True)
    if b is None:
        raise RuntimeError(f"导入后仍无法识别板卡 {dest}")
    write_board_note(dest, {"source": str(src), "source_hash": board_source_hash(src)})
    return ImportResult(b, notes)


def create_board_from_sdk(sdk_base: Path | str, sdk_board: str, name: str) -> ImportResult:
    """以 SDK 评估板为底新建板卡方案（例如还没有战队 HPM5361 板卡文件时）。"""
    src = Path(sdk_base) / "boards" / sdk_board
    if not src.is_dir():
        raise FileNotFoundError(f"SDK 中没有板卡 {sdk_board}")
    res = import_board_dir(src, sdk_base, name=name)
    cfg = Path(sdk_base) / "boards" / "openocd" / "boards" / f"{sdk_board}.cfg"
    dest = Path(res.board.board_dir)
    if cfg.is_file() and not (dest / f"{dest.name}.cfg").is_file():
        shutil.copy2(cfg, dest / f"{dest.name}.cfg")
    # SDK 1.12+ 评估板自带 tool_config.hpmpc，改名后可直接用引脚插件编辑
    old_hp = dest / "tool_config.hpmpc"
    if old_hp.is_file():
        old_hp.rename(dest / f"{dest.name}.hpmpc")
    res.notes.insert(0, f"引脚与 {sdk_board} 评估板相同，请用引脚插件改成自己板子的分配后再「套用引脚文件」")
    return res


# ----------------------------------------------------------------------
# 套用引脚文件
# ----------------------------------------------------------------------
def preview_apply_hpmpc(board: HpmBoard, hpmpc_path: Path | str, sdk_base: Path | str) -> PinmuxResult:
    return generate_pinmux(parse_hpmpc(hpmpc_path), board.board_dir, sdk_base, board.soc)


def apply_hpmpc(
    board: HpmBoard,
    hpmpc_path: Path | str,
    sdk_base: Path | str,
    backup_mgr: Optional[BackupManager] = None,
) -> PinmuxResult:
    """按引脚文件重新生成板卡的 pinmux.c / pinmux.h（必要时同步 board.c），并把引脚文件放进板卡目录。"""
    d = Path(board.board_dir)
    res = preview_apply_hpmpc(board, hpmpc_path, sdk_base)
    targets = {"pinmux.c": res.pinmux_c, "pinmux.h": res.pinmux_h}
    if res.board_c is not None:
        targets["board.c"] = res.board_c
    for fname, content in targets.items():
        p = d / fname
        if backup_mgr is not None and p.is_file():
            backup_mgr.backup_file(p, tag="hpm_pinmux", description=f"套用引脚文件前备份 {board.name}/{fname}")
        write_text_atomic(p, content, newline="\n")
    src = Path(hpmpc_path).resolve()
    dst = d / src.name
    if src != dst.resolve():
        if dst.is_file() and backup_mgr is not None:
            backup_mgr.backup_file(dst, tag="hpm_pinmux", description=f"更新 {board.name}/{dst.name} 前备份")
        shutil.copy2(src, dst)
    return res


def delete_library_board(name: str) -> None:
    d = library_dir() / validate_board_name(name)
    if d.is_dir() and d.parent.resolve() == library_dir().resolve():
        shutil.rmtree(d)


def unique_board_name(base: str, taken: set[str]) -> str:
    n = re.sub(r"[^A-Za-z0-9_]", "_", base).strip("_") or "my_board"
    if not n[0].isalpha():
        n = "b_" + n
    out, i = n, 2
    while out.lower() in {t.lower() for t in taken}:
        out, i = f"{n}_{i}", i + 1
    return out


def load_prefs() -> dict:
    try:
        data = json.loads((library_dir() / "prefs.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(**changes) -> None:
    data = load_prefs()
    data.update(changes)
    library_dir().mkdir(parents=True, exist_ok=True)
    write_text_atomic(library_dir() / "prefs.json", json.dumps(data, ensure_ascii=False, indent=2), newline="\n")


def write_board_note(board_dir: Path | str, info: dict) -> None:
    """记录方案来源（导入自哪里），只用于界面显示。"""
    p = Path(board_dir) / ".toolbox_board.json"
    p.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def read_board_note(board_dir: Path | str) -> dict:
    p = Path(board_dir) / ".toolbox_board.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


__all__ = [
    "BoardCandidate",
    "ImportResult",
    "PINMUX_EXTENSION_ID",
    "apply_hpmpc",
    "delete_library_board",
    "load_prefs",
    "save_prefs",
    "unique_board_name",
    "board_hpmpc",
    "board_source_hash",
    "find_library_board_by_source",
    "create_board_from_sdk",
    "detect_board_soc",
    "find_board_dirs",
    "import_board_dir",
    "library_dir",
    "list_library_boards",
    "preview_apply_hpmpc",
    "read_board_note",
    "validate_board_name",
    "write_board_note",
]
