"""CMakeLists.txt 的安全解析与增量注入。

不再用正则直接改写 CMake：先按 CMake 语言规则把文件切成「命令调用」（跳过 ``#`` 行注释、
``#[[ ]]`` 块注释、带转义的引号参数与 ``[[ ]]`` 方括号参数），再只在目标调用的右括号前插入新条目。
其余字节（注释、缩进、换行风格、非 UTF-8 注释）全部原样保留。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from core.backup import BackupManager
from core.textio import read_text_keep_newline, write_text_atomic

PROJECT_NAME_VARS = ("${CMAKE_PROJECT_NAME}", "${PROJECT_NAME}")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BRACKET_OPEN_RE = re.compile(r"\[(=*)\[")


class CMakeParseError(ValueError):
    """CMakeLists.txt 语法无法可靠解析（拒绝修改，避免写坏文件）。"""


@dataclass
class CMakeArg:
    raw: str
    start: int
    end: int
    quoted: bool = False

    @property
    def value(self) -> str:
        if self.quoted:
            inner = self.raw[1:-1]
            return re.sub(r"\\(.)", r"\1", inner)
        if self.raw.startswith("["):
            m = _BRACKET_OPEN_RE.match(self.raw)
            if m:
                n = len(m.group(0))
                return self.raw[n:-n]
        return self.raw


@dataclass
class CMakeCommand:
    name: str
    start: int
    open_paren: int
    close_paren: int
    args: list[CMakeArg] = field(default_factory=list)

    @property
    def lname(self) -> str:
        return self.name.lower()


def _skip_bracket(text: str, i: int) -> int:
    """i 指向 ``[``；返回方括号内容结束后的下标，不是方括号语法时返回 -1。"""
    m = _BRACKET_OPEN_RE.match(text, i)
    if not m:
        return -1
    closer = "]" + m.group(1) + "]"
    j = text.find(closer, m.end())
    if j == -1:
        raise CMakeParseError(f"位置 {i} 的方括号参数/注释未闭合")
    return j + len(closer)


def _skip_comment(text: str, i: int) -> int:
    """i 指向 ``#``；返回注释结束后的下标。"""
    if i + 1 < len(text) and text[i + 1] == "[":
        end = _skip_bracket(text, i + 1)
        if end != -1:
            return end
    j = text.find("\n", i)
    return len(text) if j == -1 else j


def _scan_quoted(text: str, i: int) -> int:
    n = len(text)
    j = i + 1
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            return j + 1
        j += 1
    raise CMakeParseError(f"位置 {i} 的引号参数未闭合")


def parse_cmake_commands(text: str) -> list[CMakeCommand]:
    """把 CMake 文本切分成顶层命令调用列表（含每个参数的原始区间）。"""
    cmds: list[CMakeCommand] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "#":
            i = _skip_comment(text, i)
            continue
        m = _IDENT_RE.match(text, i)
        if not m:
            # 非命令起始字符（例如误写的文本）：跳到行尾继续，交给 CMake 自己报错
            j = text.find("\n", i)
            i = n if j == -1 else j + 1
            continue
        name = m.group(0)
        j = m.end()
        while j < n and text[j] in " \t":
            j += 1
        if j >= n or text[j] != "(":
            i = j
            continue
        open_paren = j
        cmd = CMakeCommand(name=name, start=m.start(), open_paren=open_paren, close_paren=-1)
        depth = 1
        k = open_paren + 1
        while k < n:
            ch = text[k]
            if ch in " \t\r\n":
                k += 1
                continue
            if ch == "#":
                k = _skip_comment(text, k)
                continue
            if ch == "(":
                depth += 1
                k += 1
                continue
            if ch == ")":
                depth -= 1
                if depth == 0:
                    cmd.close_paren = k
                    break
                k += 1
                continue
            if ch == '"':
                end = _scan_quoted(text, k)
                cmd.args.append(CMakeArg(text[k:end], k, end, quoted=True))
                k = end
                continue
            if ch == "[":
                end = _skip_bracket(text, k)
                if end != -1:
                    cmd.args.append(CMakeArg(text[k:end], k, end))
                    k = end
                    continue
            start = k
            while k < n:
                ch = text[k]
                if ch == "\\":
                    k += 2
                    continue
                if ch in " \t\r\n()#\"":
                    break
                k += 1
            cmd.args.append(CMakeArg(text[start:k], start, k))
        if cmd.close_paren == -1:
            raise CMakeParseError(f"命令 {name}( 在位置 {open_paren} 处缺少右括号")
        cmds.append(cmd)
        i = cmd.close_paren + 1
    return cmds


def _norm_item(s: str, is_path: bool = True) -> str:
    """去重用的归一化：路径去掉工程根前缀并按 Windows 规则忽略大小写；宏定义只去空白，大小写敏感。"""
    v = s.strip().strip('"')
    if not is_path:
        return v
    v = v.replace("\\", "/")
    for prefix in ("${CMAKE_CURRENT_SOURCE_DIR}/", "${CMAKE_SOURCE_DIR}/", "${PROJECT_SOURCE_DIR}/", "./"):
        if v.startswith(prefix):
            v = v[len(prefix):]
    return os.path.normcase(v.rstrip("/"))


def target_names(cmds: list[CMakeCommand]) -> set[str]:
    """主目标在文件中可能出现的全部写法：${CMAKE_PROJECT_NAME}、set() 的值、project() 名与 add_executable 的字面名。"""
    names = set(PROJECT_NAME_VARS)
    for cmd in cmds:
        if not cmd.args:
            continue
        first = cmd.args[0].value
        if cmd.lname == "set" and first == "CMAKE_PROJECT_NAME" and len(cmd.args) >= 2:
            names.add(cmd.args[1].value)
        elif cmd.lname == "project" and "$" not in first:
            names.add(first)
        elif cmd.lname == "add_executable":
            names.add(first)
    return names


def _main_target_token(cmds: list[CMakeCommand]) -> str:
    """新建 target_xxx() 块时使用的目标写法：与 add_executable 保持一致。"""
    exe = next((c for c in cmds if c.lname == "add_executable" and c.args), None)
    return exe.args[0].value if exe is not None else "${CMAKE_PROJECT_NAME}"


def cmake_quote(item: str) -> str:
    """需要时给参数加引号（含空格、分号、括号、# 或引号）。"""
    if item and not re.search(r'[\s;()#"\\]', item):
        return item
    return '"' + item.replace("\\", "/").replace('"', '\\"') + '"'


def find_target_call(
    cmds: list[CMakeCommand],
    directive: str,
    require_visibility: bool = True,
) -> Optional[CMakeCommand]:
    """查找首个作用于主目标的 ``directive(<目标> [PRIVATE|PUBLIC|INTERFACE] ...)`` 调用。"""
    d = directive.lower()
    names = target_names(cmds)
    for cmd in cmds:
        if cmd.lname != d or not cmd.args:
            continue
        if cmd.args[0].value not in names:
            continue
        if require_visibility:
            if len(cmd.args) < 2 or cmd.args[1].value.upper() not in ("PRIVATE", "PUBLIC", "INTERFACE"):
                continue
        return cmd
    return None


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _arg_indent(text: str, cmd: CMakeCommand) -> str:
    for arg in cmd.args[1:]:
        ls = _line_start(text, arg.start)
        seg = text[ls:arg.start]
        if seg.strip() == "" and ls > cmd.open_paren:
            return seg
    base = text[_line_start(text, cmd.start):cmd.start]
    base = base if base.strip() == "" else ""
    return base + "    "


def _insert_before_close(text: str, cmd: CMakeCommand, items: list[str]) -> str:
    indent = _arg_indent(text, cmd)
    close = cmd.close_paren
    ls = _line_start(text, close)
    lines = "".join(f"{indent}{cmake_quote(it)}\n" for it in items)
    if text[ls:close].strip() == "" and ls > cmd.open_paren:
        return text[:ls] + lines + text[ls:]
    base = text[_line_start(text, cmd.start):cmd.start]
    base = base if base.strip() == "" else ""
    return text[:close] + "\n" + lines + base + text[close:]


def inject_items_into_cmake_text(
    content: str,
    directive: str,
    items: list[str],
    visibility: str = "PRIVATE",
    fallback_anchor: str = "add_executable",
) -> tuple[str, list[str]]:
    """向 ``directive(${CMAKE_PROJECT_NAME} PRIVATE ...)`` 去重追加条目；无该调用时在 add_executable 之后新建。"""
    if not items:
        return content, []
    cmds = parse_cmake_commands(content)
    names = target_names(cmds)
    is_path = directive.lower() != "target_compile_definitions"
    existing: set[str] = set()
    for cmd in cmds:
        if cmd.lname == directive.lower() and cmd.args and cmd.args[0].value in names:
            existing.update(_norm_item(a.value, is_path) for a in cmd.args[1:])

    added: list[str] = []
    seen_new: set[str] = set()
    for it in items:
        key = _norm_item(it, is_path)
        if key and key not in existing and key not in seen_new:
            seen_new.add(key)
            added.append(it)
    if not added:
        return content, []

    target = find_target_call(cmds, directive, require_visibility=True)
    if target is not None:
        return _insert_before_close(content, target, added), added

    token = _main_target_token(cmds)
    block = (
        f"\n{directive}({token} {visibility}\n"
        + "".join(f"    {cmake_quote(it)}\n" for it in added)
        + ")\n"
    )
    anchor = next((c for c in cmds if c.lname == fallback_anchor), None)
    if anchor is not None:
        line_end = content.find("\n", anchor.close_paren)
        if line_end == -1:
            return content + "\n" + block, added
        insert_pos = line_end + 1
        return content[:insert_pos] + block + content[insert_pos:], added
    sep = "" if content.endswith("\n") or not content else "\n"
    return content + sep + block, added


def append_link_library(content: str, link_token: str) -> tuple[str, bool]:
    """向 ``target_link_libraries(${CMAKE_PROJECT_NAME} ...)`` 追加链接项（幂等）。"""
    cmds = parse_cmake_commands(content)
    names = target_names(cmds)
    key = _norm_item(link_token)
    for cmd in cmds:
        if cmd.lname == "target_link_libraries" and cmd.args and cmd.args[0].value in names:
            if any(_norm_item(a.value) == key for a in cmd.args[1:]):
                return content, False
    target = find_target_call(cmds, "target_link_libraries", require_visibility=False)
    if target is not None:
        return _insert_before_close(content, target, [link_token]), True
    sep = "" if content.endswith("\n") else "\n"
    block = f"\ntarget_link_libraries({_main_target_token(cmds)}\n    {cmake_quote(link_token)}\n)\n"
    return content + sep + block, True


def inject_cmake_lists(
    cmake_path: Path | str,
    sources: list[str],
    include_dirs: list[str],
    defines: Optional[list[str]] = None,
    backup_mgr: Optional[BackupManager] = None,
) -> dict[str, list[str]]:
    """去重合并源码、头文件目录与宏定义到根目录 CMakeLists.txt（先解析校验，解析失败不写盘）。"""
    p = Path(cmake_path)
    if not p.is_file():
        raise FileNotFoundError(f"未找到 CMakeLists.txt：{p}")

    content, newline = read_text_keep_newline(p)
    new_content, added_src = inject_items_into_cmake_text(content, "target_sources", sources)
    new_content, added_inc = inject_items_into_cmake_text(new_content, "target_include_directories", include_dirs)
    new_content, added_def = inject_items_into_cmake_text(new_content, "target_compile_definitions", defines or [])
    parse_cmake_commands(new_content)  # 写盘前自检：结果必须仍可被完整解析

    if new_content != content:
        if backup_mgr is not None:
            backup_mgr.backup_file(p, tag="cmake_inject", description=f"注入 CMakeLists.txt 前备份 ({p.parent.name})")
        write_text_atomic(p, new_content, newline=newline)
    return {
        "added_sources": added_src,
        "added_includes": added_inc,
        "added_defines": added_def,
    }


def detect_project_name_and_chip(project_dir: Path | str) -> tuple[str, str]:
    """从 CMakeLists.txt / .ld / .ioc 推断工程名与芯片型号；无法识别芯片时返回空字符串。"""
    root = Path(project_dir)
    proj_name = root.name
    chip_hint = ""

    cmake_file = root / "CMakeLists.txt"
    if cmake_file.is_file():
        text, _ = read_text_keep_newline(cmake_file)
        try:
            cmds = parse_cmake_commands(text)
        except CMakeParseError:
            cmds = []
        for cmd in cmds:
            if cmd.lname == "set" and len(cmd.args) >= 2 and cmd.args[0].value == "CMAKE_PROJECT_NAME":
                proj_name = cmd.args[1].value
                break
        else:
            for cmd in cmds:
                if cmd.lname == "project" and cmd.args and "$" not in cmd.args[0].value:
                    proj_name = cmd.args[0].value
                    break

    for ioc in sorted(root.glob("*.ioc")):
        text = ioc.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"^Mcu\.(?:CPN|UserName|Name)=(STM32[A-Z0-9]+)", text, re.IGNORECASE | re.MULTILINE)
        if m:
            chip_hint = m.group(1).upper()
            break

    if not chip_hint:
        for ld in sorted(root.glob("*.ld")):
            m = re.search(r"(STM32[A-Z0-9]+)", ld.name, re.IGNORECASE)
            if m:
                chip_hint = m.group(1).upper()
                break

    return proj_name, chip_hint


_SKIP_SCAN_DIRS = {"build", ".git", ".vscode", ".cache", "cmake-build-debug", "cmake-build-release", "node_modules"}


def scan_user_sources(
    project_dir: Path | str,
    user_dirs: tuple[str, ...] = ("User", "App", "BSP", "Modules"),
) -> tuple[list[str], list[str]]:
    """扫描自建源码目录，返回相对 POSIX 路径的 (sources, include_dirs)。"""
    root = Path(project_dir).resolve()
    sources: list[str] = []
    include_dirs: set[str] = set()

    for dirname in user_dirs:
        sub = root / dirname
        if not sub.is_dir():
            continue
        has_any = False
        for cur, dirnames, filenames in os.walk(sub):
            dirnames[:] = sorted(d for d in dirnames if d.lower() not in _SKIP_SCAN_DIRS and not d.startswith("."))
            cur_path = Path(cur)
            for fname in sorted(filenames):
                ext = Path(fname).suffix.lower()
                rel = (cur_path / fname).relative_to(root).as_posix()
                if ext in (".c", ".cpp", ".cc", ".cxx"):
                    sources.append(rel)
                    has_any = True
                elif ext in (".h", ".hpp", ".hh"):
                    include_dirs.add(cur_path.relative_to(root).as_posix())
                    has_any = True
        if has_any:
            include_dirs.add(sub.relative_to(root).as_posix())

    return sorted(set(sources)), sorted(include_dirs)


# ----------------------------------------------------------------------
# 读取工程真实的目标 CPU 编译参数（供 CMSIS-DSP 编库与 .clangd 使用）
# ----------------------------------------------------------------------
_FLAG_RES = {
    "mcpu": re.compile(r"-mcpu=([A-Za-z0-9+._-]+)"),
    "mfpu": re.compile(r"-mfpu=([A-Za-z0-9._-]+)"),
    "mfloat-abi": re.compile(r"-mfloat-abi=(hard|softfp|soft)"),
}


def _flags_from_text(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for key, rx in _FLAG_RES.items():
        m = rx.search(text)
        if m:
            found[key] = m.group(1)
    return found


def detect_target_cpu_flags(project_dir: Path | str) -> dict[str, str]:
    """按 compile_commands.json → CubeMX 工具链 .cmake → CMakeLists.txt 的顺序读取 -mcpu / -mfpu / -mfloat-abi。"""
    root = Path(project_dir)
    for cc in (root / "build" / "Debug" / "compile_commands.json", root / "build" / "compile_commands.json"):
        if cc.is_file():
            try:
                entries = json.loads(cc.read_text(encoding="utf-8", errors="ignore"))
                for e in entries[:20]:
                    cmd = e.get("command") or " ".join(e.get("arguments") or [])
                    flags = _flags_from_text(cmd)
                    if "mcpu" in flags:
                        return flags
            except (OSError, ValueError, AttributeError):
                pass
    candidates: list[Path] = sorted((root / "cmake").glob("*.cmake")) if (root / "cmake").is_dir() else []
    candidates.append(root / "CMakeLists.txt")
    for f in candidates:
        if f.is_file():
            flags = _flags_from_text(f.read_text(encoding="utf-8", errors="ignore"))
            if "mcpu" in flags:
                return flags
    return {}


def read_build_presets(project_dir: Path | str) -> tuple[list[str], dict[str, str]]:
    """读取 CMakePresets.json，返回 (buildPreset 名称列表, buildPreset → configurePreset 映射)。"""
    p = Path(project_dir) / "CMakePresets.json"
    if not p.is_file():
        return [], {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return [], {}
    names: list[str] = []
    mapping: dict[str, str] = {}
    for bp in data.get("buildPresets") or []:
        if isinstance(bp, dict) and bp.get("name"):
            names.append(str(bp["name"]))
            mapping[str(bp["name"])] = str(bp.get("configurePreset") or bp["name"])
    return names, mapping


def iter_project_files(root: Path, suffixes: Iterable[str], skip_dirs: Iterable[str]) -> Iterable[Path]:
    """遍历工程源文件（跳过构建、版本库与指定目录）。"""
    skip = {d.lower() for d in skip_dirs} | _SKIP_SCAN_DIRS
    suf = tuple(s.lower() for s in suffixes)
    for cur, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip]
        for fname in filenames:
            if fname.lower().endswith(suf):
                yield Path(cur) / fname
