"""统一的 .vscode/ 与 .clangd 生成管线（STM32 CMake / 先楫 HPM CMake / 老 SES 工程共用）。

旧版 STM32 与 HPM 各自拼一套 JSON，策略一改就漏一边。这里集中处理：
- 单工程 / Monorepo 总仓的路径换算（``${workspaceFolder}/<子目录>``）；
- 团队共享模式：仓库内只写 ``${config:...}`` 占位符，本机绝对路径一律留在用户全局 settings.json；
- tasks.json / launch.json 默认按 label / name 幂等合并，保留用户自己的任务、compounds、inputs 与顶层注释；
- 所有 shell 任务显式指定 PowerShell，不依赖用户默认终端；
- 命令行里出现的路径统一做 PowerShell 单引号转义，OpenOCD 的 Tcl 命令统一用 ``{}`` 包裹路径。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.backup import BackupManager
from core.jsonc import merge_jsonc_object_file, read_jsonc_file
from core.textio import append_line_if_missing, read_text_keep_newline, write_text_atomic

# clangd 只允许执行这些交叉编译器来探测系统头文件（不放开 **/*gcc*，防止仓库里的恶意 compile_commands 借机执行任意程序）
QUERY_DRIVER = (
    "--query-driver="
    "**/arm-none-eabi-gcc*,**/arm-none-eabi-g++*,"
    "**/riscv32-unknown-elf-gcc*,**/riscv32-unknown-elf-g++*"
)
CLANGD_BASE_ARGS = [
    "--background-index",
    "--completion-style=detailed",
    "--header-insertion=never",
    QUERY_DRIVER,
]

POWERSHELL_TASK_SHELL = {
    "executable": "powershell.exe",
    "args": ["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"],
}

TOOLBOX_TASK_MARK = "stm32-toolbox"  # 写在 task / launch 的 "detail" 前缀里，便于识别工具箱生成的条目


def ps_quote(value: str) -> str:
    """PowerShell 单引号字面量（单引号翻倍转义）。"""
    return "'" + value.replace("'", "''") + "'"


def tcl_brace(value: str) -> str:
    """OpenOCD Tcl 花括号字面量：路径含空格时也能作为单个参数，且不受 shell 引号规则影响。"""
    if "{" in value or "}" in value:
        raise ValueError(f"路径中不能包含花括号：{value}")
    return "{" + value + "}"


def to_posix(path_str: str) -> str:
    return path_str.replace("\\", "/") if path_str else ""


# ----------------------------------------------------------------------
# 工作区布局
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class WorkspaceLayout:
    project_dir: Path
    workspace_dir: Path
    rel_sub: str  # "." 表示单工程

    @property
    def is_monorepo(self) -> bool:
        return self.rel_sub != "."

    @property
    def cwd_var(self) -> str:
        return "${workspaceFolder}" if not self.is_monorepo else f"${{workspaceFolder}}/{self.rel_sub}"

    @property
    def vscode_dir(self) -> Path:
        return self.workspace_dir / ".vscode"

    def in_project(self, rel_path: str) -> str:
        return f"{self.cwd_var}/{rel_path.lstrip('/')}"


def resolve_layout(project_dir: Path | str, workspace_root: Optional[Path | str] = None) -> WorkspaceLayout:
    """计算工程相对总仓的子目录；工程不在总仓内时直接报错，绝不把绝对路径写进 ${workspaceFolder} 拼接。"""
    proj = Path(project_dir).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"工程目录不存在：{proj}")
    if not workspace_root:
        return WorkspaceLayout(proj, proj, ".")
    ws = Path(workspace_root).resolve()
    if not ws.is_dir():
        raise FileNotFoundError(f"总仓根目录不存在：{ws}")
    rel = os.path.relpath(proj, ws)
    if rel == ".":
        return WorkspaceLayout(proj, ws, ".")
    if rel.startswith("..") or os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
        raise ValueError(f"工程目录 {proj} 不在总仓根目录 {ws} 之内，无法按 Monorepo 合并。")
    return WorkspaceLayout(proj, ws, rel.replace("\\", "/"))


# ----------------------------------------------------------------------
# 文件写入（统一备份 + 保留注释）
# ----------------------------------------------------------------------
def write_text_with_backup(
    path: Path,
    content: str,
    backup_mgr: Optional[BackupManager],
    tag: str,
    description: str = "",
) -> bool:
    """内容有变化时才备份并原子写入，返回是否写入。"""
    if path.is_file():
        old, newline = read_text_keep_newline(path)
        if old == content.replace("\r\n", "\n"):
            return False
    else:
        newline = "\n"
    if backup_mgr is not None:
        backup_mgr.backup_file(path, tag=tag, description=description or f"更新 {path.name} 前备份")
    write_text_atomic(path, content, newline=newline)
    return True


def merge_settings(
    settings_path: Path,
    updates: dict[str, Any],
    backup_mgr: Optional[BackupManager],
    tag: str,
) -> bool:
    """把 updates 合并进工作区 settings.json（保留注释），返回原文件中的注释是否得以保留。"""
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if backup_mgr is not None:
        backup_mgr.backup_file(settings_path, tag=tag, description=f"更新 {settings_path.name} 前备份")
    res = merge_jsonc_object_file(settings_path, updates)
    return res.preserved_format or not res.had_comments


def _is_build_group(t: dict) -> bool:
    g = t.get("group")
    return g == "build" or (isinstance(g, dict) and g.get("kind") == "build")


def _is_toolbox_task(t: dict) -> bool:
    return str(t.get("detail", "")).startswith(f"[{TOOLBOX_TASK_MARK}]")


def merge_vscode_tasks_file(
    tasks_path: Path | str,
    new_tasks: list[dict],
    merge_existing: bool = True,
    backup_mgr: Optional[BackupManager] = None,
    backup_tag: str = "vscode_tasks",
) -> Path:
    """按 label 幂等合并 tasks.json。

    - 默认保留用户已有任务（merge_existing=False 时才整份替换）；
    - 绝不改动用户自己任务的 group / isDefault；
    - 工作区内已有其他默认 build 任务，或本次新增多个 build 任务时，新任务都不抢 isDefault，
      Ctrl+Shift+B 会弹出选择列表。
    """
    p = Path(tasks_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    existing_obj: dict = {}
    if merge_existing and p.is_file():
        loaded = read_jsonc_file(p, default={})
        if isinstance(loaded, dict):
            existing_obj = loaded

    new_labels = {str(t.get("label", "")) for t in new_tasks}
    kept = [
        t for t in (existing_obj.get("tasks") or [])
        if isinstance(t, dict) and str(t.get("label", "")) not in new_labels
    ] if merge_existing else []

    prepared = [dict(t) for t in new_tasks]
    kept = [dict(t) for t in kept]
    new_build = [t for t in prepared if _is_build_group(t)]
    if len(new_build) + sum(1 for t in kept if _is_build_group(t)) > 1:
        # 多个 build 任务并存（典型多板 Monorepo）：取消工具箱自己生成任务的 isDefault，
        # 让 Ctrl+Shift+B 弹出选择列表；用户手写任务的 group 一律不动。
        for t in new_build:
            t["group"] = "build"
        for t in kept:
            if _is_toolbox_task(t) and _is_build_group(t):
                t["group"] = "build"

    merged_tasks = kept + prepared
    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag=backup_tag, description=f"更新 {p.name} 前备份")
    updates: dict[str, Any] = {"tasks": merged_tasks}
    if "version" not in existing_obj:
        updates = {"version": "2.0.0", **updates}
    if merge_existing:
        merge_jsonc_object_file(p, updates)
    else:
        write_text_atomic(p, _dump({"version": "2.0.0", "tasks": merged_tasks}))
    return p


def merge_vscode_launch_file(
    launch_path: Path | str,
    new_configs: list[dict],
    merge_existing: bool = True,
    backup_mgr: Optional[BackupManager] = None,
    backup_tag: str = "vscode_launch",
) -> Path:
    """按 name 幂等合并 launch.json（保留 compounds / inputs 等顶层键与注释）。"""
    p = Path(launch_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    existing_obj: dict = {}
    if merge_existing and p.is_file():
        loaded = read_jsonc_file(p, default={})
        if isinstance(loaded, dict):
            existing_obj = loaded

    new_names = {str(c.get("name", "")) for c in new_configs}
    kept = [
        c for c in (existing_obj.get("configurations") or [])
        if isinstance(c, dict) and str(c.get("name", "")) not in new_names
    ] if merge_existing else []
    merged = kept + [dict(c) for c in new_configs]

    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag=backup_tag, description=f"更新 {p.name} 前备份")
    updates: dict[str, Any] = {"configurations": merged}
    if "version" not in existing_obj:
        updates = {"version": "0.2.0", **updates}
    if merge_existing:
        merge_jsonc_object_file(p, updates)
    else:
        write_text_atomic(p, _dump({"version": "0.2.0", "configurations": merged}))
    return p


def _dump(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


# ----------------------------------------------------------------------
# 任务构造
# ----------------------------------------------------------------------
def shell_task(
    label: str,
    command: str,
    args: Optional[list[str]] = None,
    cwd: Optional[str] = None,
    group: Any = None,
    depends_on: Optional[str] = None,
    problem_matcher: Optional[list[str]] = None,
    echo: bool = False,
    clear: bool = True,
    background: bool = False,
    detail: str = "",
) -> dict:
    """统一的 shell 任务（显式指定 PowerShell，不依赖用户默认终端）。"""
    options: dict[str, Any] = {"shell": POWERSHELL_TASK_SHELL}
    if cwd:
        options["cwd"] = cwd
    task: dict[str, Any] = {"label": label, "type": "shell", "command": command}
    if args is not None:
        task["args"] = args
    task["options"] = options
    if group is not None:
        task["group"] = group
    if depends_on:
        task["dependsOn"] = depends_on
    if background:
        task["isBackground"] = True
    task["presentation"] = {"echo": echo, "clear": clear}
    task["problemMatcher"] = problem_matcher if problem_matcher is not None else []
    task["detail"] = f"[{TOOLBOX_TASK_MARK}] {detail}".strip()
    return task


# 编译输出里算作 error 的行：gcc / ld / collect2 / CMake / ninja / make（逐个匹配，命令里不出现 | 字符）
_PS_ERR_PATTERNS = (
    r": error[: ]",
    r": fatal error:",
    r"undefined reference to",
    r"multiple definition of",
    r"collect2(\.exe)?: error",
    r"ld(\.exe)?: cannot find",
    r"^CMake Error",
    r"^ninja: error",
    r"^make(\[\d+\])?: \*\*\*",
)
MAX_LISTED_ERRORS = 50


def build_log_rel(elf_rel: str) -> str:
    """完整编译日志的位置：放在输出目录（build/ 或 Output/）下，已被 .gitignore 忽略。"""
    top = Path(elf_rel.replace("\\", "/")).parts[0] if elf_rel and not Path(elf_rel).is_absolute() else "build"
    return f"{top}/last_build.log"


def ps_stale_build_guard(build_dir_rel: str) -> str:
    """工程文件夹被移动 / 改名后，构建目录里的 CMakeCache.txt 仍记着旧位置，CMake 会拒绝编译。

    编译前比较 CMakeCache 的 CMAKE_HOME_DIRECTORY 与当前目录（任务 cwd 就是工程目录），不一致就删掉这个构建目录，
    随后的「没有构建文件就先配置」会在新位置重新配置。只删构建产物，不动源码。
    """
    bd = ps_quote(build_dir_rel)
    return (
        f"$bc = Join-Path {bd} 'CMakeCache.txt'; "
        "if (Test-Path -LiteralPath $bc) { "
        "$m = Select-String -LiteralPath $bc -Pattern '^CMAKE_HOME_DIRECTORY:INTERNAL=(.*)$'; "
        "if ($m) { $old = $m.Matches[0].Groups[1].Value; $cur = (Get-Location).Path; "
        "if ($old.Replace('\\', '/').TrimEnd('/') -ne $cur.Replace('\\', '/').TrimEnd('/')) { "
        "Write-Host ('[..] 工程文件夹已移动（原位置 ' + $old + '），在新位置重新配置 CMake') -ForegroundColor Yellow; "
        f"Remove-Item -LiteralPath {bd} -Recurse -Force }} }} }}; "
    )


def ps_build_command(build_cmd: str, elf_rel: str, title: str, size_unit: str = "KB") -> str:
    """固定格式的编译输出（PowerShell 5.1 可用，命令里不含 | 与双引号，VS Code 原样传给 powershell -Command）：

    - 成功：一行 ``[OK] <标题>：0 error，N warning，<固件> <大小>（<耗时> s）``；
    - 失败：一行 ``[FAIL] <标题>：N error，N warning（退出码 X，<耗时> s）``，下面逐行列出去重后的 error
      （原样的 gcc 格式，VS Code 问题面板仍能识别并跳转），超过 50 条时只列前 50 条；
      没有识别到 error 行（例如工具没找到）时列出输出的最后 20 行；
    - 完整输出写入 <输出目录>/last_build.log。
    build_cmd 里需要提前结束时用 return（不要用 exit，否则摘要不会输出）。
    """
    div = "1KB" if size_unit == "KB" else "1MB"
    digits = 1 if size_unit == "KB" else 2
    t = ps_quote(title)
    elf = ps_quote(elf_rel)
    log = ps_quote(build_log_rel(elf_rel))
    pats = "@(" + ",".join(ps_quote(x) for x in _PS_ERR_PATTERNS) + ")"
    parts = [
        "$t0 = Get-Date",
        f"Write-Host ('[..] ' + {t} + ' 编译中...') -ForegroundColor Cyan",
        "$global:LASTEXITCODE = -1",
        f"$o = & {{ {build_cmd} }} 2>&1",
        "$rc = $LASTEXITCODE",
        "$lines = @(foreach ($x in @($o)) { if ($null -ne $x) { $x.ToString() } })",
        f"$log = {log}",
        "$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log)",
        "[IO.File]::WriteAllLines((Join-Path (Get-Location) $log), [string[]]$lines)",
        "$err = [Collections.Generic.List[string]]::new(); $seen = @{}; $wseen = @{}",
        f"$pats = {pats}",
        "for ($i = 0; $i -lt $lines.Count; $i++) { $l = $lines[$i]; $hit = $false; foreach ($p in $pats) { if ($l -match $p) { $hit = $true; break } }; "
        "if ($hit) { if (-not $seen.ContainsKey($l)) { $seen[$l] = 1; $err.Add($l); "
        # CMake Error 的说明在后面几行（缩进），一起列出
        r"if ($l -match '^CMake Error') { for ($j = $i + 1; $j -lt $lines.Count -and $j -le $i + 6 -and $lines[$j] -match '^\s+\S'; $j++) { $err.Add($lines[$j]) } } } } "
        "elseif ($l -match ': warning: ') { $wseen[$l] = 1 } }",
        "$wn = $wseen.Count",
        "$s = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)",
        "if ($rc -eq 0) { "
        f"$f = Get-Item -LiteralPath {elf} -ErrorAction SilentlyContinue; "
        f"if ($f) {{ $sz = '，' + $f.Name + ' ' + [math]::Round($f.Length/{div},{digits}) + ' {size_unit}' }} else {{ $sz = '，未找到 ' + {elf} }}; "
        f"Write-Host ('[OK] ' + {t} + '：0 error，' + $wn + ' warning' + $sz + '（' + $s + ' s）') -ForegroundColor Green "
        "} else { "
        "if ($err.Count -gt 0) { "
        f"Write-Host ('[FAIL] ' + {t} + '：' + $seen.Count + ' error，' + $wn + ' warning（退出码 ' + $rc + '，' + $s + ' s）') -ForegroundColor Red; "
        f"$n = [math]::Min($err.Count, {MAX_LISTED_ERRORS}); for ($i = 0; $i -lt $n; $i++) {{ Write-Host $err[$i] -ForegroundColor Red }}; "
        f"if ($err.Count -gt $n) {{ Write-Host ('... 另有 ' + ($err.Count - $n) + ' 行，见 ' + $log) -ForegroundColor Red }} "
        "} else { "
        f"Write-Host ('[FAIL] ' + {t} + '（退出码 ' + $rc + '，' + $s + ' s）：没有识别到 error 行，以下是输出的最后 20 行') -ForegroundColor Red; "
        "$k = [math]::Max(0, $lines.Count - 20); for ($i = $k; $i -lt $lines.Count; $i++) { Write-Host $lines[$i] } "
        "}; "
        "Write-Host ('完整输出：' + $log) -ForegroundColor DarkGray; exit $rc }",
    ]
    return "; ".join(parts)


def openocd_program_cmd(firmware: str, address: str = "") -> str:
    addr = f" {address}" if address else ""
    return f"program {tcl_brace(firmware)}{addr} verify reset exit"


# ----------------------------------------------------------------------
# .clangd 模板
# ----------------------------------------------------------------------
def clangd_yaml(
    compilation_database: str = "",
    add_flags: Optional[list[str]] = None,
    remove_flags: Optional[list[str]] = None,
    suppress_path_regex: str = "",
) -> str:
    """生成 .clangd（只写相对路径与编译器无关的参数，可直接提交 Git）。"""
    lines = ["CompileFlags:"]
    if compilation_database:
        lines.append(f"  CompilationDatabase: {compilation_database}")
    if add_flags:
        lines.append("  Add:")
        lines.extend(f'    - "{f.replace(chr(34), chr(92) + chr(34))}"' for f in add_flags)
    if remove_flags:
        lines.append("  Remove:")
        lines.extend(f"    - {f}" for f in remove_flags)
    if suppress_path_regex:
        lines += [
            "---",
            "If:",
            f"  PathMatch: {suppress_path_regex}",
            "Diagnostics:",
            '  Suppress: "*"',
        ]
    return "\n".join(lines) + "\n"


ARM_GCC_ONLY_FLAGS = ["-fcyclomatic-complexity", "-mthumb-interwork", "-fstack-usage", "-fcallgraph-info*"]
RISCV_GCC_ONLY_FLAGS = ["-mabi=*", "-march=*", "-mcmodel=*", "-mcpu=*", "-mext-dsp", "-fcyclomatic-complexity", "-fstack-usage"]


def ensure_gitignore_entry(project_dir: Path, entry: str, backup_mgr: Optional[BackupManager]) -> bool:
    gi = project_dir / ".gitignore"
    text = gi.read_text(encoding="utf-8", errors="ignore") if gi.is_file() else ""
    if entry in {ln.strip() for ln in text.splitlines()}:
        return False
    if backup_mgr is not None:
        backup_mgr.backup_file(gi, tag="gitignore", description=f"追加 {entry} 到 .gitignore 前备份")
    return append_line_if_missing(gi, entry)


# ----------------------------------------------------------------------
# 结果汇总
# ----------------------------------------------------------------------
@dataclass
class WorkspaceWriteResult:
    files: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def sanitize_label_prefix(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip()
