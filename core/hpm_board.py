"""先楫 hpm_sdk 元数据：板卡 / 例程 / 编译类型（与官方 start_gui 使用同一套 yaml 规则）。

数据来源（全部只读）：
- ``hpm_sdk/boards/<board>/<board>.yaml``：soc、openocd-soc、openocd-probe、on-board-ram、feature、excluded_samples
- ``hpm_sdk/samples/**/app.yaml``：dependency（支持 ``a || b``）、excluded_targets、excluded_boards、linked_project
- ``hpm_sdk/soc/<series>/<soc>/soc_modules.list`` 与 ``hpm_soc_ip_feature.h``：SoC 自带 IP
- ``<sdk_env>/cmd_params.yaml``：hpm-build-type 及其对板卡的要求、各 SoC 默认编译类型
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import yaml

# cmd_params.yaml 缺失时的兜底（取自 hpm_sdk 1.13.0 自带的 cmd_params.yaml）
_FALLBACK_BUILD_TYPES: dict[str, dict] = {
    "ram": {},
    "flash_xip": {},
    "flash_sdram_xip": {"on-board-ram": ["sdram"]},
    "flash_uf2": {},
    "flash_sdram_uf2": {"on-board-ram": ["sdram"]},
    "flash_dfu": {},
    "flash_sdram_dfu": {"on-board-ram": ["sdram"]},
    "sec_core_img": {"feature": ["multicore"]},
    "flash_xip_hybrid": {"feature": ["hybrid_xpi"]},
}
_FALLBACK_DEFAULT_TYPES = {"default": ["flash_sdram_xip", "flash_xip"]}

BUILD_TYPE_DESC = {
    "ram": "RAM 运行（只适合调试，掉电后程序丢失）",
    "flash_xip": "Flash XIP（烧录后掉电重启仍可运行）",
    "flash_sdram_xip": "Flash XIP + 外部 SDRAM（大缓冲 / 显示类工程）",
    "flash_uf2": "UF2 拖放升级镜像",
    "flash_sdram_uf2": "UF2 + 外部 SDRAM",
    "flash_dfu": "DFU 升级镜像",
    "flash_sdram_dfu": "DFU + 外部 SDRAM",
    "sec_core_img": "第二核镜像（由 core0 工程自动构建，不单独选择）",
    "flash_xip_hybrid": "Hybrid XPI",
}

_SKIP_COPY_DIRS = {"build", ".git", ".vscode", "__pycache__"}


# ----------------------------------------------------------------------
# 板卡
# ----------------------------------------------------------------------
@dataclass
class HpmBoard:
    name: str
    board_dir: str
    soc: str = ""
    device: str = ""
    openocd_soc: str = ""
    openocd_probe: str = ""
    on_board_ram: str = ""  # 例如 "sdram"；无外部 RAM 为空
    features: list[str] = field(default_factory=list)
    excluded_samples: list[str] = field(default_factory=list)
    custom: bool = False  # 用户自定义板卡（BOARD_SEARCH_PATH）

    @property
    def display_label(self) -> str:
        tag = " [自定义]" if self.custom else ""
        ram = f" + {self.on_board_ram.upper()}" if self.on_board_ram else ""
        return f"{self.name}{tag} — {self.soc}{ram}"

    @property
    def board_cfg_name(self) -> str:
        return f"boards/{self.name}.cfg"


def _load_yaml(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _str_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def parse_board_yaml(yaml_path: Path | str, custom: bool = False) -> Optional[HpmBoard]:
    p = Path(yaml_path)
    info = _load_yaml(p).get("board")
    if not isinstance(info, dict):
        return None
    ram = info.get("on-board-ram")
    ram_type = str(ram.get("type", "")).strip().lower() if isinstance(ram, dict) else ""
    return HpmBoard(
        name=p.stem,
        board_dir=str(p.parent),
        soc=str(info.get("soc", "") or "").strip(),
        device=str(info.get("device", "") or "").strip(),
        openocd_soc=str(info.get("openocd-soc", "") or "").strip(),
        openocd_probe=str(info.get("openocd-probe", "") or "").strip(),
        on_board_ram=ram_type,
        features=_str_list(info.get("feature")),
        excluded_samples=[s.replace("\\", "/").strip("/") for s in _str_list(info.get("excluded_samples"))],
        custom=custom,
    )


def _board_in_dir(d: Path, custom: bool) -> Optional[HpmBoard]:
    y = d / f"{d.name}.yaml"
    if y.is_file() and (d / "CMakeLists.txt").is_file():
        return parse_board_yaml(y, custom=custom)
    return None


def list_hpm_boards(sdk_base: Path | str, user_board_dirs: Iterable[Path | str] = ()) -> list[HpmBoard]:
    """列出 SDK 官方板卡 + 用户自定义板卡（规则同 start_gui：当前目录或其第一级子目录含同名 yaml 与 CMakeLists.txt）。"""
    boards: list[HpmBoard] = []
    root = Path(sdk_base) / "boards"
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if d.is_dir():
                b = _board_in_dir(d, custom=False)
                if b:
                    boards.append(b)
    seen = {b.name for b in boards}
    for ud in user_board_dirs:
        ud = Path(ud)
        if not ud.is_dir():
            continue
        found = _board_in_dir(ud, custom=True)
        cands = [found] if found else [_board_in_dir(c, custom=True) for c in sorted(ud.iterdir()) if c.is_dir()]
        for b in cands:
            if b and b.name not in seen:
                boards.append(b)
                seen.add(b.name)
    return boards


# ----------------------------------------------------------------------
# OpenOCD 脚本
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class HpmOpenocdCfg:
    probe_cfg: str
    soc_cfg: str
    board_cfg: str
    board_cfg_dir: str = ""  # 自定义板卡的 cfg 所在目录（需额外 -s）


def single_core_variant(scripts_dir: Path | str, openocd_soc: str) -> str:
    """若存在 <soc>-single-core.cfg 则返回其名字（只调试 Core0 时用），否则返回空。"""
    if "dual-core" not in openocd_soc:
        return ""
    cand = openocd_soc.replace("dual-core", "single-core")
    return cand if (Path(scripts_dir) / "soc" / f"{cand}.cfg").is_file() else ""


def resolve_openocd_cfg(board: HpmBoard, scripts_dir: Path | str, probe_cfg: str = "", single_core: bool = False) -> HpmOpenocdCfg:
    soc = board.openocd_soc
    if single_core:
        soc = single_core_variant(scripts_dir, soc) or soc
    probe = probe_cfg or (f"probes/{board.openocd_probe}.cfg" if board.openocd_probe else "probes/cmsis_dap.cfg")
    if board.custom:
        own = Path(board.board_dir) / f"{board.name}.cfg"
        if own.is_file():
            return HpmOpenocdCfg(probe, f"soc/{soc}.cfg", own.name, str(Path(board.board_dir)))
    return HpmOpenocdCfg(probe, f"soc/{soc}.cfg", board.board_cfg_name)


# ----------------------------------------------------------------------
# SoC 能力
# ----------------------------------------------------------------------
def soc_dir(sdk_base: Path | str, soc: str) -> Optional[Path]:
    root = Path(sdk_base) / "soc"
    if not soc or not root.is_dir():
        return None
    for series in root.iterdir():
        cand = series / soc
        if cand.is_dir():
            return cand
    return None


def soc_capabilities(sdk_base: Path | str, soc: str) -> tuple[set[str], set[str]]:
    """返回 (ip 列表, ip_feature 列表)，与 check_board_cap.py 的判定一致。"""
    d = soc_dir(sdk_base, soc)
    ips: set[str] = set()
    feats: set[str] = set()
    if d is None:
        return ips, feats
    mods = d / "soc_modules.list"
    if mods.is_file():
        for line in mods.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"HPMSOC_HAS_HPMSDK_(\w+)", line)
            if m:
                ips.add(m.group(1).lower())
    feat_h = d / "hpm_soc_ip_feature.h"
    if feat_h.is_file():
        for line in feat_h.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"^#define\s+(HPM_IP_FEATURE_\w+)\s+1", line)
            if m:
                feats.add(m.group(1))
    return ips, feats


def _dep_satisfied(dep: str, board_feats: set[str], ips: set[str], ip_feats: set[str]) -> bool:
    for item in (x.strip() for x in dep.split("||")):
        if not item:
            continue
        if item.startswith("ip_feature_"):
            if f"HPM_{item}".upper() in ip_feats:
                return True
        elif item in board_feats or item in ips:
            return True
    return False


# ----------------------------------------------------------------------
# 编译类型
# ----------------------------------------------------------------------
@dataclass
class BuildTypeRules:
    types: dict[str, dict]
    defaults: dict[str, list[str]]


def load_build_type_rules(sdk_env_root: Path | str) -> BuildTypeRules:
    data = _load_yaml(Path(sdk_env_root) / "cmd_params.yaml")
    raw = data.get("hpm-build-type")
    types: dict[str, dict] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            types[str(k)] = v if isinstance(v, dict) else {}
    dft = data.get("default-type")
    defaults = {str(k): _str_list(v) for k, v in dft.items()} if isinstance(dft, dict) else {}
    return BuildTypeRules(types or dict(_FALLBACK_BUILD_TYPES), defaults or dict(_FALLBACK_DEFAULT_TYPES))


def _unify_target(name: str) -> str:
    """同 check_excluded_targets.py：debug/release → ram_debug；无后缀 → *_debug。"""
    n = name.strip().lower()
    if re.match(r"^(debug|release)", n):
        return "ram_" + n
    if not n.endswith(("debug", "release")):
        return n + "_debug"
    return n


def _board_inits_ext_ram(board: HpmBoard) -> bool:
    p = Path(board.board_dir) / "board.c"
    try:
        return "_init_ext_ram" in p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def available_build_types(
    board: HpmBoard,
    rules: BuildTypeRules,
    sdk_base: Path | str = "",
    excluded_targets: Iterable[str] = (),
    include_sec_core: bool = False,
) -> list[str]:
    ips, _ = soc_capabilities(sdk_base, board.soc) if sdk_base else (set(), set())
    feats = set(board.features) | ips
    excluded = {_unify_target(t) for t in excluded_targets}
    out: list[str] = []
    for bt, req in rules.types.items():
        if bt == "sec_core_img" and not include_sec_core:
            continue
        need_ram = _str_list(req.get("on-board-ram"))
        if need_ram and board.on_board_ram not in need_ram:
            continue
        if need_ram and board.custom and not _board_inits_ext_ram(board):
            continue  # 板卡 board.c 没有实现 _init_ext_ram（启动代码要调用它），选了会链接失败
        need_feat = _str_list(req.get("feature"))
        if need_feat and not all(f in feats for f in need_feat):
            continue
        if f"{bt}_debug" in excluded:
            continue
        out.append(bt)
    return out


def default_build_type(board: HpmBoard, rules: BuildTypeRules, available: list[str]) -> str:
    order = rules.defaults.get(board.soc) or rules.defaults.get("default") or []
    for bt in order:
        if bt in available:
            return bt
    for bt in ("flash_xip", "flash_sdram_xip"):
        if bt in available:
            return bt
    return available[0] if available else "flash_xip"


# ----------------------------------------------------------------------
# 例程
# ----------------------------------------------------------------------
@dataclass
class HpmSample:
    rel: str  # 相对 hpm_sdk 的路径，如 samples/hello_world
    sample_dir: str
    supported: bool = True
    reason: str = ""
    excluded_targets: list[str] = field(default_factory=list)
    linked_project: str = ""  # 例如 ../core1（双核例程）

    @property
    def name(self) -> str:
        return self.rel[len("samples/"):] if self.rel.startswith("samples/") else self.rel


def _is_hpm_app(cmake_path: Path) -> bool:
    try:
        return "find_package(hpm-sdk" in cmake_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def list_hpm_samples(sdk_base: Path | str, board: Optional[HpmBoard] = None, show_secondary_core: bool = False) -> list[HpmSample]:
    """列出 hpm_sdk/samples 下的例程；给定 board 时按 dependency / excluded_* 标出是否支持。"""
    base = Path(sdk_base)
    root = base / "samples"
    if not root.is_dir():
        return []
    ips: set[str] = set()
    ip_feats: set[str] = set()
    board_feats: set[str] = set()
    if board:
        ips, ip_feats = soc_capabilities(base, board.soc)
        board_feats = set(board.features)

    secondary: set[str] = set()
    found: list[HpmSample] = []
    for d, subs, files in os.walk(root):
        subs[:] = sorted(s for s in subs if s not in _SKIP_COPY_DIRS)
        if "CMakeLists.txt" not in files or not _is_hpm_app(Path(d) / "CMakeLists.txt"):
            continue
        sd = Path(d)
        rel = sd.relative_to(base).as_posix()
        app = _load_yaml(sd / "app.yaml") if (sd / "app.yaml").is_file() else {}
        linked = app.get("linked_project")
        linked_path = str(linked.get("project_path", "")) if isinstance(linked, dict) else ""
        if linked_path:
            secondary.add((sd / linked_path).resolve().as_posix())
        s = HpmSample(rel=rel, sample_dir=str(sd), excluded_targets=_str_list(app.get("excluded_targets")), linked_project=linked_path)
        if board:
            if rel in board.excluded_samples:
                s.supported, s.reason = False, "该板卡 yaml 中列为 excluded_samples"
            elif board.name.lower() in {x.lower() for x in _str_list(app.get("excluded_boards"))}:
                s.supported, s.reason = False, "例程 app.yaml 排除了该板卡"
            else:
                missing = [dep for dep in _str_list(app.get("dependency")) if not _dep_satisfied(dep, board_feats, ips, ip_feats)]
                if missing:
                    s.supported, s.reason = False, "缺少：" + ", ".join(missing)
        found.append(s)
    if not show_secondary_core:
        found = [s for s in found if Path(s.sample_dir).resolve().as_posix() not in secondary]
    return found


# ----------------------------------------------------------------------
# 新建工程：复制例程（含 ../ 引用的兄弟目录）
# ----------------------------------------------------------------------
_REL_REF = re.compile(r'(?:\$\{CMAKE_CURRENT_SOURCE_DIR\}/)?((?:\.\./)+[^\s)"]*)')


def _escaping_refs(cmake_dir: Path) -> list[Path]:
    """CMakeLists.txt 中以 ../ 开头的路径（IAR 专用的 sdk_iar_cc_preinclude 除外）。"""
    try:
        text = (cmake_dir / "CMakeLists.txt").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    out: list[Path] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.lower().startswith("sdk_iar_"):
            continue
        for m in _REL_REF.finditer(s):
            out.append((cmake_dir / m.group(1)).resolve())
    return out


def sample_copy_plan(sample_dir: Path | str, samples_root: Path | str) -> tuple[Path, list[Path]]:
    """计算复制方案：(公共根目录, 需要复制的目录列表)。

    例程用 ../common、../core1、../SSC 等相对路径引用兄弟目录时，只复制这些目录，并保持它们相对公共根目录的位置，
    这样 CMakeLists.txt 不用改。引用的是文件时复制其所在目录（同目录头文件通常也会被包含）。
    """
    sd = Path(sample_dir).resolve()
    sr = Path(samples_root).resolve()
    needed = [sd]
    app = _load_yaml(sd / "app.yaml") if (sd / "app.yaml").is_file() else {}
    linked = app.get("linked_project")
    projects = [sd]
    if isinstance(linked, dict) and linked.get("project_path"):
        lp = (sd / str(linked["project_path"])).resolve()
        if lp.is_dir():
            needed.append(lp)
            projects.append(lp)
    for proj in projects:
        for ref in _escaping_refs(proj):
            target = ref if ref.is_dir() else ref.parent
            # 指向 samples/ 之外（SDK 本体）的路径由 HPM_SDK_BASE 解析，不需要复制
            if sr in target.parents and target.is_dir():
                needed.append(target)
    common = Path(os.path.commonpath([str(p) for p in needed]))
    if common == sr or sr not in common.parents:
        common = sd
        needed = [sd]
    # 去掉被其它条目包含的子目录
    uniq = sorted(set(needed), key=lambda p: len(p.parts))
    plan: list[Path] = []
    for p in uniq:
        if not any(q == p or q in p.parents for q in plan):
            plan.append(p)
    return common, plan


def blank_app_files(project_name: str) -> dict[str, str]:
    """空白工程（不带 user_template 里 HPM6750 专用的链接脚本，任何板卡都能用）。"""
    cmake = (
        "cmake_minimum_required(VERSION 3.13)\n\n"
        "find_package(hpm-sdk REQUIRED HINTS $ENV{HPM_SDK_BASE})\n\n"
        f"project({project_name})\n\n"
        "sdk_app_inc(inc)\n"
        "sdk_app_src(src/main.c)\n\n"
        "generate_ide_projects()\n"
    )
    main_c = (
        "#include <stdio.h>\n"
        '#include "board.h"\n\n'
        "int main(void)\n"
        "{\n"
        "    board_init();\n"
        '    printf("hello from %s\\n", BOARD_NAME);\n'
        "    while (1) {\n"
        "    }\n"
        "    return 0;\n"
        "}\n"
    )
    return {"CMakeLists.txt": cmake, "src/main.c": main_c, "inc/.gitkeep": ""}


_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")


def validate_project_name(name: str) -> str:
    n = name.strip()
    if not _NAME_RE.match(n):
        raise ValueError("工程名只能包含字母、数字、下划线和短横线，且不能以数字开头。")
    return n


def create_hpm_project(
    sdk_base: Path | str,
    dest_parent: Path | str,
    project_name: str,
    sample: Optional[HpmSample] = None,
) -> Path:
    """在 dest_parent/project_name 下新建工程，返回 CMake 工程目录（双核例程返回 core0 目录）。

    - sample=None：生成空白工程；
    - 否则复制例程，必要时连同 ../common、../core1、../SSC 等兄弟目录一起复制，保持相对路径不变。
    目标目录已存在且非空时拒绝覆盖。
    """
    name = validate_project_name(project_name)
    dest = Path(dest_parent) / name
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"目标目录已存在且不为空：{dest}")
    tmp = dest.with_name(dest.name + ".creating")
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        if sample is None:
            for rel, content in blank_app_files(name).items():
                p = tmp / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8", newline="\n")
            project_rel = Path(".")
        else:
            samples_root = Path(sdk_base) / "samples"
            src_root, dirs = sample_copy_plan(sample.sample_dir, samples_root)
            for d in dirs:
                shutil.copytree(d, tmp / d.relative_to(src_root), ignore=shutil.ignore_patterns(*_SKIP_COPY_DIRS), dirs_exist_ok=True)
            project_rel = Path(sample.sample_dir).resolve().relative_to(src_root)
        if dest.exists():
            dest.rmdir()
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return dest / project_rel


__all__ = [
    "BUILD_TYPE_DESC",
    "BuildTypeRules",
    "HpmBoard",
    "HpmOpenocdCfg",
    "HpmSample",
    "available_build_types",
    "blank_app_files",
    "create_hpm_project",
    "default_build_type",
    "list_hpm_boards",
    "list_hpm_samples",
    "load_build_type_rules",
    "parse_board_yaml",
    "resolve_openocd_cfg",
    "sample_copy_plan",
    "single_core_variant",
    "soc_capabilities",
    "soc_dir",
    "validate_project_name",
]
