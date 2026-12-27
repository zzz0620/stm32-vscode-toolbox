"""战队库（robofusionlib、裁判系统、遥控等 git 子模块）随工程一起带走，并保持可以重新拉取。

做法：
- 新工程目录初始化为 git 仓库（已是仓库就沿用），每个战队库作为子模块登记：
  写 ``.gitmodules``（url / branch 照搬原仓库的 .gitmodules），把原仓库里的子模块 git 数据（.git/modules/<名字>）一起复制过来，
  再把子模块指向的 commit 写进新仓库的索引（gitlink）。这样：
  - 不联网也能直接编译（工作区文件就是原来的文件，包括未提交的修改）；
  - 以后 ``git submodule update --remote`` / ``git pull`` 能直接拉取最新版本；
  - 拷到别的电脑后 ``git clone --recursive`` 就会自动拉取子模块。
- 原仓库里子模块有未提交的修改时，原样带过来并在说明里列出，方便你决定提交还是丢弃。
- 来源目录不是 git 子模块（只是普通文件夹）时退化为普通复制，并说明无法重新拉取。
"""

from __future__ import annotations

import configparser
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from core.hpm.common import RTOS_HEADERS, copy_ignore, git, git_available, is_sdk_header
from core.hpm.ses import find_ses_main_project, parse_emproject

TEAM_LIB_NAMES = ("robofusionlib", "rm_referee_system", "rm_remote_control_system")


@dataclass
class LibSource:
    name: str  # 目录名，例如 robofusionlib
    path: Path  # 源目录（工作区）
    url: str = ""  # 远程地址
    branch: str = ""  # .gitmodules 里登记的分支
    commit: str = ""  # 当前 HEAD
    gitdir: Optional[Path] = None  # 子模块 git 数据目录（.git/modules/<名字> 或目录里的 .git）
    dirty: list[str] = field(default_factory=list)

    @property
    def is_git(self) -> bool:
        return self.gitdir is not None and bool(self.commit)


def _parse_gitmodules(repo: Path) -> dict[str, dict[str, str]]:
    """{子模块路径: {url, branch}}"""
    f = repo / ".gitmodules"
    if not f.is_file():
        return {}
    cp = configparser.ConfigParser()
    try:
        cp.read_string(f.read_text(encoding="utf-8", errors="ignore"))
    except configparser.Error:
        return {}
    out: dict[str, dict[str, str]] = {}
    for sec in cp.sections():
        m = re.match(r'submodule\s+"(.+)"', sec)
        if not m:
            continue
        path = cp.get(sec, "path", fallback=m.group(1)).strip()
        out[path] = {"url": cp.get(sec, "url", fallback="").strip(), "branch": cp.get(sec, "branch", fallback="").strip()}
    return out


def _resolve_gitdir(lib: Path) -> Optional[Path]:
    g = lib / ".git"
    if g.is_dir():
        return g
    if g.is_file():
        m = re.match(r"gitdir:\s*(.+)", g.read_text(encoding="utf-8", errors="ignore").strip())
        if m:
            p = Path(m.group(1).strip())
            p = p if p.is_absolute() else (lib / p)
            return p.resolve() if p.exists() else None
    return None


def inspect_lib(lib_dir: Path | str) -> LibSource:
    d = Path(lib_dir).resolve()
    src = LibSource(d.name, d)
    meta = _parse_gitmodules(d.parent).get(d.name, {})
    src.branch = meta.get("branch", "")
    src.gitdir = _resolve_gitdir(d)
    if src.gitdir is None:
        return src
    rc, out = git(["rev-parse", "HEAD"], d)
    src.commit = out if rc == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else ""
    rc, out = git(["remote", "get-url", "origin"], d)
    src.url = out if rc == 0 else meta.get("url", "")
    if not src.url:
        src.url = meta.get("url", "")
    if not src.branch:  # .gitmodules 没登记分支：记下当前所在分支，git submodule update --remote 才会拉对分支
        rc, out = git(["symbolic-ref", "-q", "--short", "HEAD"], d)
        src.branch = out if rc == 0 and out and " " not in out else ""
    rc, out = git(["status", "--porcelain"], d)
    src.dirty = [ln.strip() for ln in out.splitlines() if ln.strip()] if rc == 0 else []
    return src


def find_team_libs(search_dirs: Iterable[Path | str], names: Iterable[str] = TEAM_LIB_NAMES) -> dict[str, LibSource]:
    """在给定仓库里找战队库：优先选是 git 子模块、且不为空的副本。"""
    out: dict[str, LibSource] = {}
    for name in names:
        best: Optional[LibSource] = None
        for root in search_dirs:
            d = Path(root) / name
            try:
                if not d.is_dir() or not any(p for p in d.iterdir() if p.name != ".git"):
                    continue
            except OSError:
                continue
            s = inspect_lib(d)
            if best is None or (s.is_git and not best.is_git):
                best = s
            if best.is_git:
                break
        if best is not None:
            out[name] = best
    return out


# ----------------------------------------------------------------------
def _copy_worktree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=copy_ignore(), dirs_exist_ok=True)


def _write_gitmodules(repo: Path, entries: list[tuple[str, str, str]]) -> None:
    """用 git config -f 写 .gitmodules（会正确转义 Windows 路径里的反斜杠等字符）；已有的条目不动。"""
    have = set(_parse_gitmodules(repo))
    for path, url, branch in entries:
        if path in have:
            continue
        git(["config", "-f", ".gitmodules", f"submodule.{path}.path", path], repo)
        git(["config", "-f", ".gitmodules", f"submodule.{path}.url", url], repo)
        if branch:
            git(["config", "-f", ".gitmodules", f"submodule.{path}.branch", branch], repo)


def add_team_libs(repo: Path | str, libs: dict[str, LibSource], rel_parent: str = "") -> list[str]:
    """把战队库放进 repo/<rel_parent>/<名字>，并登记为 git 子模块。返回说明。"""
    repo = Path(repo)
    notes: list[str] = []
    if not libs:
        return notes
    use_git = git_available() and any(s.is_git for s in libs.values())
    if use_git and not (repo / ".git").exists():
        rc, out = git(["init", "-q"], repo)
        if rc != 0:
            notes.append(f"[注意] git init 失败（{out}），战队库按普通文件夹复制")
            use_git = False
        else:
            gi = repo / ".gitignore"
            if not gi.exists():
                gi.write_text("build/\nbuild_*/\nOutput/\n.cache/\ncompile_commands.json\n", encoding="utf-8", newline="\n")
            notes.append("新工程已初始化为 git 仓库（战队库作为子模块登记）")
    entries: list[tuple[str, str, str]] = []
    for name, s in libs.items():
        sub_path = f"{rel_parent.strip('/')}/{name}".strip("/")
        dst = repo / sub_path
        _copy_worktree(s.path, dst)
        if not (use_git and s.is_git and s.url):
            notes.append(f"已复制 {sub_path}（来源不是 git 子模块，以后无法用 git 拉取更新）")
            continue
        modules = repo / ".git" / "modules" / sub_path
        if modules.exists():
            shutil.rmtree(modules)
        shutil.copytree(s.gitdir, modules)
        # 让子模块 git 数据指向新位置
        cfg = modules / "config"
        if cfg.is_file():
            text = cfg.read_text(encoding="utf-8", errors="ignore")
            rel_wt = Path("../" * (len(Path(sub_path).parts) + 2)).as_posix().rstrip("/") + f"/{sub_path}"
            text = re.sub(r"(?m)^\s*worktree\s*=.*$", f"\tworktree = {rel_wt}", text)
            if "worktree" not in text:
                text = text.replace("[core]", f"[core]\n\tworktree = {rel_wt}", 1)
            cfg.write_text(text, encoding="utf-8", newline="\n")
        depth = len(Path(sub_path).parts)
        (dst / ".git").write_text(f"gitdir: {'../' * depth}.git/modules/{sub_path}\n", encoding="utf-8", newline="\n")
        entries.append((sub_path, s.url, s.branch))
        rc, out = git(["update-index", "--add", "--cacheinfo", f"160000,{s.commit},{sub_path}"], repo)
        if rc != 0:
            notes.append(f"[注意] {sub_path} 登记子模块失败（{out}）")
            continue
        git(["config", "-f", ".git/config", f"submodule.{sub_path}.url", s.url], repo)
        git(["config", "-f", ".git/config", f"submodule.{sub_path}.active", "true"], repo)
        msg = f"已带入战队库 {sub_path}（git 子模块，{s.url}，commit {s.commit[:7]}" + (f"，分支 {s.branch}" if s.branch else "") + "）"
        if s.dirty:
            msg += f"；原仓库里有 {len(s.dirty)} 处未提交的修改，已原样带过来：{', '.join(s.dirty[:4])}"
        notes.append(msg)
    if entries:
        _write_gitmodules(repo, entries)
        git(["add", ".gitmodules"], repo)
        notes.append("以后更新战队库：在工程根目录运行 git submodule update --remote（拉取 .gitmodules 里登记分支的最新版本）")
    return notes


# ----------------------------------------------------------------------
# 新建工程「附带战队库」：按参考工程实际编译的文件带库
# ----------------------------------------------------------------------
_INC_RE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
_CMAKE_CALL_RE = re.compile(r"^\s*(sdk_app_src|sdk_src|sdk_inc|sdk_app_inc)\s*\(([^)]*)\)", re.M | re.I)
# 只在 STM32（RM C 板）分支里出现的头文件，HPM 下不会被包含
_FOREIGN_HEADERS = {"main.h", "cmsis_os.h", "cmsis_os2.h"}
CONFIG_DIR = "team_config"


@dataclass
class TeamLibPlan:
    ref_project: Path  # 参考工程目录
    libs: dict[str, LibSource]  # 库目录名 → 来源
    sources: list[str]  # 编译的库文件，相对库的父目录：robofusionlib/driver/can/drv_can.c
    includes: list[str]  # 头文件目录，同上
    config_headers: dict[str, Path]  # 参考工程里、库需要的配置头文件（rfl_config.h 等）
    needs_freertos: bool = False
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        lines = [f"参考工程：{self.ref_project}"]
        for name, s in self.libs.items():
            n = sum(1 for x in self.sources if x.split("/", 1)[0] == name)
            kind = f"git 子模块 {s.commit[:7]}" + (f"，分支 {s.branch}" if s.branch else "") if s.is_git else "普通文件夹（不能 git 拉取）"
            lines.append(f"✔ {name}：编译 {n} 个文件（{kind}）")
        if self.config_headers:
            lines.append("✔ 配置头文件：" + "、".join(self.config_headers))
        if self.needs_freertos:
            lines.append("! 库用到 FreeRTOS，会自动启用 FreeRTOS")
        lines += [f"! {w}" for w in self.warnings]
        return "\n".join(lines)


def _ref_build_lists(ref: Path) -> tuple[Path, list[Path], list[Path], list[Path]]:
    """(工程目录, 源文件, 头文件目录, 工程里 SDK 的头文件目录)；ref 可以是工程目录或仓库根目录。"""
    cands = [ref] + ([d for d in sorted(ref.iterdir()) if d.is_dir() and not d.name.startswith(".")] if ref.is_dir() else [])
    for d in cands:
        emp = find_ses_main_project(d)
        if emp is not None:
            info = parse_emproject(emp, config_name="Debug")
            sdk_support = next((c for c in emp.parent.iterdir() if c.is_dir() and c.name.lower() == "sdk_support"), None)
            incs = [Path(i) for i in info.include_dirs if Path(i).is_dir()]

            def in_sdk(p: Path) -> bool:
                try:
                    return sdk_support is not None and p.resolve().is_relative_to(sdk_support.resolve())
                except OSError:
                    return False

            return emp.parent, [Path(s) for s in info.source_files], [i for i in incs if not in_sdk(i)], [i for i in incs if in_sdk(i)]
        cm = d / "CMakeLists.txt"
        if cm.is_file():
            text = cm.read_text(encoding="utf-8", errors="ignore")
            if "find_package(hpm-sdk" not in text.replace(" ", ""):
                continue
            srcs: list[Path] = []
            incs: list[Path] = []
            for m in _CMAKE_CALL_RE.finditer(text):
                for tok in m.group(2).split():
                    tok = tok.strip('"').replace("${CMAKE_CURRENT_SOURCE_DIR}/", "")
                    if "$" in tok:
                        continue
                    p = (d / tok).resolve()
                    (srcs if m.group(1).lower().endswith("src") else incs).append(p)
            return d, srcs, incs, []
    raise ValueError(f"{ref} 里没有找到 SES（.emProject）或 hpm_sdk CMake 工程，无法确定要带哪些战队库文件")


def _lib_of(p: Path, base: Path) -> Optional[tuple[str, str]]:
    """工程外的路径 → (库目录名, 库内相对路径)。"""
    try:
        rel = p.resolve().relative_to(base.resolve())
    except ValueError:
        return None
    if len(rel.parts) < 1:
        return None
    return rel.parts[0], "/".join(rel.parts[1:])


def discover_lib_dirs(template_dir: Path | str, tops: Iterable[str], max_dirs: int = 800) -> list[Path]:
    """在模板仓库附近（同级仓库及其子目录）找包含这些战队库的仓库，用来补齐没拉取的子模块。"""
    tops = [x for x in tops if x]
    if not tops:
        return []
    t = Path(template_dir).resolve()
    repo = t.parent
    roots = [repo.parent, repo.parent.parent]
    seen: set[Path] = {repo}
    out: list[Path] = []
    scanned = 0

    def has_lib(d: Path) -> bool:
        for top in tops:
            lib = d / top
            try:
                if lib.is_dir() and any(lib.iterdir()):
                    return True
            except OSError:
                continue
        return False

    for root in roots:
        try:
            level1 = [c for c in sorted(root.iterdir()) if c.is_dir() and not c.name.startswith(".")]
        except OSError:
            continue
        for c in level1:
            try:
                subs = [g for g in sorted(c.iterdir()) if g.is_dir() and not g.name.startswith(".")]
            except OSError:
                subs = []
            for d in (c, *subs):
                scanned += 1
                if scanned > max_dirs:
                    return out
                rd = d.resolve()
                if rd in seen:
                    continue
                seen.add(rd)
                try:
                    if has_lib(d):
                        out.append(d)
                except OSError:
                    continue
    return out


def plan_team_libs(ref_project: Path | str, extra_search: Iterable[Path | str] = ()) -> TeamLibPlan:
    """分析参考工程实际编译的战队库文件、头文件目录与库依赖的配置头文件。"""
    ref = Path(ref_project).resolve()
    proj, srcs, incs, sdk_incs = _ref_build_lists(ref)
    base = proj.parent
    lib_srcs: list[str] = []
    lib_incs: list[str] = []
    names: list[str] = []
    for kind, items in (("src", srcs), ("inc", incs)):
        for p in items:
            try:
                p.resolve().relative_to(proj.resolve())
                continue  # 工程自己的文件
            except ValueError:
                pass
            hit = _lib_of(p, base)
            if hit is None:
                continue
            name, rest = hit
            if name.lower() in ("sdk_support", "hpm_sdk"):
                continue
            if name not in names:
                names.append(name)
            (lib_srcs if kind == "src" else lib_incs).append(f"{name}/{rest}".rstrip("/"))
    if not names:
        raise ValueError(f"参考工程 {proj.name} 没有编译工程目录之外的战队库（robofusionlib 等）")
    plan = TeamLibPlan(proj, {}, list(dict.fromkeys(lib_srcs)), list(dict.fromkeys(lib_incs)), {})

    # 库来源：参考工程旁边的子模块；没拉取（空目录）时在附近仓库找
    search: list[Path] = [base, *[Path(x) for x in extra_search if str(x).strip()]]
    libs = find_team_libs(search, names)
    missing = [n for n in names if n not in libs]
    if missing:
        libs.update(find_team_libs(discover_lib_dirs(proj, missing), missing))
        missing = [n for n in names if n not in libs]
    if missing:
        raise FileNotFoundError("参考工程用到的战队库找不到或是空目录（git 子模块未拉取）：" + "、".join(missing))
    plan.libs = {n: libs[n] for n in names}
    for n, s in plan.libs.items():
        if s.path.resolve() != (base / n).resolve():
            plan.notes.append(f"{n}：参考工程旁边的子模块没拉取，改用 {s.path}")

    # 头文件：从编译的库文件出发逐级找 #include，库里没有、参考工程里有的就是需要带过去的配置头文件
    def real(rel: str) -> Path:
        name, _, rest = rel.partition("/")
        return plan.libs[name].path / rest

    lib_inc_dirs = [real(i) for i in plan.includes]
    own_inc_dirs = [i for i in incs if _lib_of(i, base) is None or i.resolve().is_relative_to(proj.resolve())]
    sdk_names: set[str] = set()
    for d in sdk_incs:
        try:
            sdk_names |= {f.name.lower() for f in d.iterdir() if f.suffix.lower() == ".h"}
        except OSError:
            pass

    def find_in(dirs: list[Path], name: str) -> Optional[Path]:
        for d in dirs:
            f = d / name
            if f.is_file():
                return f
        return None

    queue = [real(s) for s in plan.sources]
    seen: set[Path] = set()
    unresolved: set[str] = set()
    while queue:
        f = queue.pop()
        if f in seen or not f.is_file():
            continue
        seen.add(f)
        text = f.read_text(encoding="utf-8", errors="ignore")
        for inc in _INC_RE.findall(text):
            low = inc.lower()
            hit = find_in([f.parent, *lib_inc_dirs], inc)
            if hit is not None:
                queue.append(hit)
                continue
            if low in RTOS_HEADERS:
                plan.needs_freertos = True
                continue
            if low in _FOREIGN_HEADERS or low in sdk_names or is_sdk_header(low):
                continue
            own = find_in(own_inc_dirs, inc)
            if own is not None:
                plan.config_headers.setdefault(Path(inc).name, own)
                queue.append(own)
            else:
                unresolved.add(inc)
    if unresolved:
        plan.warnings.append("库里引用了找不到的头文件（可能在未启用的 #if 分支里）：" + "、".join(sorted(unresolved)))
    return plan


_RFL_CORE = {"HPM6750": "RFL_CORE_WPIE_HPM6750", "HPM5361": "RFL_CORE_WPIE_HPM5361"}


def _fix_rfl_core(cfg: Path, soc: str, cfg_dirs: list[Path]) -> Optional[str]:
    """rfl_config.h 里的 RFL_CONFIG_CORE 按新工程芯片设置（参考工程可能是别的主控）。"""
    want = _RFL_CORE.get(soc.upper())
    if not want or not cfg.is_file():
        return None
    text = cfg.read_text(encoding="utf-8", errors="surrogateescape")
    m = re.search(r"^(\s*#\s*define\s+RFL_CONFIG_CORE\s+)(\w+)", text, re.M)
    if not m or m.group(2) == want:
        return None
    text = text[: m.start(2)] + want + text[m.end(2):]
    hdr = f"rfl_core_{want[len('RFL_CORE_'):].lower()}.h"
    if hdr not in text and any((d / hdr).is_file() for d in cfg_dirs):
        first = re.search(r'^\s*#\s*include\s+"rfl_core_[^"]+"\s*$', text, re.M)
        pos = first.end() if first else m.start()
        text = text[:pos] + f'\n#include "{hdr}"' + text[pos:]
    cfg.write_text(text, encoding="utf-8", errors="surrogateescape", newline="")
    return f"{cfg.name}：RFL_CONFIG_CORE 按新工程芯片改为 {want}（参考工程是 {m.group(2)}）"


def attach_team_libs(plan: TeamLibPlan, repo: Path | str, proj: Path | str, soc: str = "") -> tuple[list[str], list[str]]:
    """把库作为 git 子模块放进 repo 根目录，配置头文件复制到 proj/team_config/。返回 (CMake 行, 说明)。"""
    import os

    repo, proj = Path(repo), Path(proj)
    notes = list(plan.notes)
    notes += add_team_libs(repo, plan.libs)
    cfg_dir = proj / CONFIG_DIR
    lines: list[str] = []
    if plan.config_headers:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        for name, src in plan.config_headers.items():
            shutil.copy2(src, cfg_dir / name)
        notes.append(f"已从参考工程复制配置头文件到 {CONFIG_DIR}/：" + "、".join(plan.config_headers) + "（按新工程需要修改）")
        lines.append(f"sdk_inc({CONFIG_DIR})")
        rfl = cfg_dir / "rfl_config.h"
        msg = _fix_rfl_core(rfl, soc, [repo / i for i in plan.includes]) if soc else None
        if msg:
            notes.append(msg)

    def rel(x: str) -> str:
        return Path(os.path.relpath(repo / x, proj)).as_posix()

    lines += [f"sdk_inc({rel(i)})" for i in plan.includes]
    lines += [f"sdk_app_src({rel(s)})" for s in plan.sources]
    notes.append(f"已把参考工程编译的 {len(plan.sources)} 个战队库文件加入 CMakeLists.txt（与参考工程一致，其余库文件未加入）")
    return lines, notes


def register_copied_libs(repo: Path | str, copied: dict[str, Path]) -> list[str]:
    """复刻工程时已普通复制的兄弟目录：是 git 子模块的改为登记子模块（rel 路径 → 来源目录）。"""
    libs = {}
    for rel, src in copied.items():
        s = inspect_lib(src)
        if s.is_git and s.url:
            libs[rel] = s
    if not libs:
        return []
    notes: list[str] = []
    by_parent: dict[str, dict[str, LibSource]] = {}
    for rel, s in libs.items():
        parent, _, name = rel.replace("\\", "/").rpartition("/")
        s.name = name
        by_parent.setdefault(parent, {})[name] = s
    for parent, group in by_parent.items():
        notes += add_team_libs(repo, group, rel_parent=parent)
    return notes


__all__ = [
    "CONFIG_DIR",
    "LibSource",
    "TEAM_LIB_NAMES",
    "TeamLibPlan",
    "add_team_libs",
    "attach_team_libs",
    "find_team_libs",
    "git_available",
    "inspect_lib",
    "plan_team_libs",
    "register_copied_libs",
]
