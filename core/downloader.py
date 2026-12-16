"""工具链下载解压、User PATH 安全前置、独立 SVD 芯片库与 Keil Pack 镜像离线安装模块。

安全约束：
1. 默认安装根目录为 E:\\Tools\\，允许用户自选，绝不硬编码 C 盘。
2. PATH 更新仅支持当前用户 User PATH（先自动备份原值，绝不删除已有路径，绝不触碰 Machine PATH）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.backup import BackupManager
from core.env_scanner import CREATE_NO_WINDOW, get_raw_user_path

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class ToolDownloadSpec:
    key: str
    display_name: str
    version: str
    url: str
    target_subdir: str
    expected_exe: str
    github_repo: str = ""
    asset_keyword: str = ""
    sha256: str = ""
    description: str = ""


# 主流稳定版工具链下载源（支持代理下载与 GitHub Releases 最新资源兜底）
TOOLCHAIN_CATALOG: list[ToolDownloadSpec] = [
    ToolDownloadSpec(
        key="openocd",
        display_name="xPack OpenOCD",
        version="0.12.0-4",
        url="https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v0.12.0-4/xpack-openocd-0.12.0-4-win32-x64.zip",
        target_subdir="openocd",
        expected_exe="openocd.exe",
        github_repo="xpack-dev-tools/openocd-xpack",
        asset_keyword="win32-x64.zip",
        description="完整版 OpenOCD（含 stm32h7x.cfg / cmsis-dap.cfg 等全系列脚本）",
    ),
    ToolDownloadSpec(
        key="clangd",
        display_name="clangd",
        version="latest",
        url="",
        target_subdir="clangd",
        expected_exe="clangd.exe",
        github_repo="clangd/clangd",
        asset_keyword="clangd-windows-",
        description="LLVM clangd C/C++ 语言服务器（实时查最新 Windows Release）",
    ),
    ToolDownloadSpec(
        key="ninja",
        display_name="Ninja",
        version="latest",
        url="",
        target_subdir="ninja",
        expected_exe="ninja.exe",
        github_repo="ninja-build/ninja",
        asset_keyword="ninja-win.zip",
        description="极速并行构建器（配合 CMake Preset 使用）",
    ),
    ToolDownloadSpec(
        key="cmake",
        display_name="CMake",
        version="latest",
        url="",
        target_subdir="cmake",
        expected_exe="cmake.exe",
        github_repo="Kitware/CMake",
        asset_keyword="windows-x86_64.zip",
        description="CMake 构建系统（便携 ZIP，无需安装器）",
    ),
    ToolDownloadSpec(
        key="arm-gcc",
        display_name="Arm GNU Toolchain (arm-none-eabi-gcc)",
        version="14.3.Rel1",
        url="https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/arm-gnu-toolchain-14.3.rel1-mingw-w64-i686-arm-none-eabi.zip",
        target_subdir="arm-gnu-toolchain",
        expected_exe="arm-none-eabi-gcc.exe",
        description="Arm 官方 GCC 交叉编译器 + GDB（约 300MB，建议开启代理）",
    ),
]

# 开源 cmsis-svd-data 常用 STM32 芯片映射（免 Keil 独立 SVD）
SVD_CATALOG: dict[str, tuple[str, str]] = {
    "STM32F103": ("STM32F103.svd", "data/STMicro/STM32F103.svd"),
    "STM32F407": ("STM32F407.svd", "data/STMicro/STM32F407.svd"),
    "STM32F429": ("STM32F429.svd", "data/STMicro/STM32F429.svd"),
    "STM32G474": ("STM32G474.svd", "data/STMicro/STM32G474.svd"),
    "STM32H743": ("STM32H743.svd", "data/STMicro/STM32H743.svd"),
    "STM32H750": ("STM32H750.svd", "data/STMicro/STM32H750.svd"),
    "STM32L476": ("STM32L476.svd", "data/STMicro/STM32L476.svd"),
    "STM32U575": ("STM32U575.svd", "data/STMicro/STM32U575.svd"),
}

SVD_RAW_MIRRORS: list[str] = [
    "https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/{rel_path}",
    "https://cdn.jsdelivr.net/gh/cmsis-svd/cmsis-svd-data@main/{rel_path}",
]

# Arm 官方 Open-CMSIS-Pack GitHub 镜像映射（绕过 keilpack.azureedge.net 超时）
KEIL_PACK_REPOS: dict[str, dict[str, str]] = {
    "STM32F1xx_DFP": {
        "repo": "Open-CMSIS-Pack/STM32F1xx_DFP",
        "fallback_repo": "STMicroelectronics/cmsis-pack-stm32f1xx",
        "desc": "STM32F1 系列芯片支持包（如 STM32F103C8/RB）",
    },
    "STM32F4xx_DFP": {
        "repo": "Open-CMSIS-Pack/STM32F4xx_DFP",
        "fallback_repo": "STMicroelectronics/cmsis-pack-stm32f4xx",
        "desc": "STM32F4 系列芯片支持包（如 STM32F407/F429）",
    },
    "STM32G4xx_DFP": {
        "repo": "Open-CMSIS-Pack/STM32G4xx_DFP",
        "fallback_repo": "STMicroelectronics/cmsis-pack-stm32g4xx",
        "desc": "STM32G4 系列芯片支持包（如 STM32G474）",
    },
    "STM32H7xx_DFP": {
        "repo": "Open-CMSIS-Pack/STM32H7xx_DFP",
        "fallback_repo": "STMicroelectronics/cmsis-pack-stm32h7xx",
        "desc": "STM32H7 系列芯片支持包（如 STM32H743/H750）",
    },
    "STM32L4xx_DFP": {
        "repo": "Open-CMSIS-Pack/STM32L4xx_DFP",
        "fallback_repo": "STMicroelectronics/cmsis-pack-stm32l4xx",
        "desc": "STM32L4 系列芯片支持包（如 STM32L476）",
    },
}


def build_opener(proxy_url: str = "") -> urllib.request.OpenerDirector:
    """构建支持显式代理或直连（禁用环境代理）的 urllib opener。"""
    if proxy_url and proxy_url.strip():
        p = proxy_url.strip()
        if "://" not in p:
            p = f"http://{p}"
        handler = urllib.request.ProxyHandler({"http": p, "https": p})
    else:
        # 显式传入空字典关闭默认系统代理，确保界面关闭代理时真正直连
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def _http_get_json(url: str, proxy_url: str = "", timeout: float = 20.0) -> dict:
    opener = build_opener(proxy_url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "STM32-VSCode-Toolbox/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_github_release_asset(
    repo: str,
    asset_keyword: str,
    proxy_url: str = "",
) -> tuple[str, str, str]:
    """查询 GitHub Latest Release，返回 (tag_name, asset_name, download_url)。"""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    data = _http_get_json(api_url, proxy_url=proxy_url)
    tag = str(data.get("tag_name") or "")
    assets = data.get("assets") or []
    kw_low = asset_keyword.lower()
    for asset in assets:
        name = str(asset.get("name") or "")
        if kw_low in name.lower() and not name.lower().endswith(".sha256"):
            return tag, name, str(asset.get("browser_download_url") or "")
    raise RuntimeError(f"在 {repo} ({tag}) 中未找到匹配 '{asset_keyword}' 的资产文件")


def download_file(
    url: str,
    dest_path: Path | str,
    proxy_url: str = "",
    expected_sha256: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    timeout: float = 30.0,
) -> Path:
    """带进度回调与可选 SHA256 校验的文件下载（临时文件落盘后原子重命名）。"""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    opener = build_opener(proxy_url)
    req = urllib.request.Request(url, headers={"User-Agent": "STM32-VSCode-Toolbox/1.0"})

    hasher = hashlib.sha256()
    downloaded = 0
    start_ts = time.monotonic()

    try:
        with opener.open(req, timeout=timeout) as resp, tmp.open("wb") as fp:
            total = int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fp.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    elapsed = max(time.monotonic() - start_ts, 0.001)
                    speed_kb = downloaded / 1024.0 / elapsed
                    speed_str = f"{speed_kb / 1024.0:.2f} MB/s" if speed_kb >= 1024 else f"{speed_kb:.0f} KB/s"
                    progress_cb(downloaded, total, speed_str)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise

    if expected_sha256:
        actual = hasher.hexdigest().lower()
        if actual != expected_sha256.lower():
            tmp.unlink(missing_ok=True)
            raise ValueError(f"SHA256 校验失败：期望 {expected_sha256}，实际 {actual}")

    os.replace(tmp, dest)
    return dest


def _safe_extract_zip(zip_path: Path, extract_dir: Path) -> None:
    """防 Zip-Slip 路径穿越的安全解压。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (extract_dir / member.filename).resolve()
            target.relative_to(root_resolved)  # 若越界会抛出 ValueError
        zf.extractall(extract_dir)


def _locate_executable(search_root: Path, expected_exe: str) -> Optional[Path]:
    """解压后定位目标可执行文件所在路径。"""
    low = expected_exe.lower()
    for path in search_root.rglob("*"):
        if path.is_file() and path.name.lower() == low:
            return path.resolve()
    return None


def download_and_install_tool(
    spec: ToolDownloadSpec,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> Path:
    """下载、校验并解压工具到 `<install_root>/<subdir>`，返回可执行文件所在 bin 目录。"""
    root = Path(install_root)
    cache_dir = root / "_downloads"
    target_dir = root / spec.target_subdir
    cache_dir.mkdir(parents=True, exist_ok=True)

    url = spec.url
    filename = Path(url).name if url else ""
    if not url and spec.github_repo:
        if log_cb:
            log_cb(f"正在查询 {spec.github_repo} 最新 Release...")
        tag, asset_name, resolved_url = resolve_github_release_asset(
            spec.github_repo, spec.asset_keyword, proxy_url=proxy_url
        )
        url = resolved_url
        filename = asset_name
        if log_cb:
            log_cb(f"匹配到版本 {tag}：{asset_name}")

    archive_path = cache_dir / (filename or f"{spec.key}.zip")
    if log_cb:
        log_cb(f"开始下载 {spec.display_name}：{url}")
    download_file(
        url=url,
        dest_path=archive_path,
        proxy_url=proxy_url,
        expected_sha256=spec.sha256,
        progress_cb=progress_cb,
    )

    if log_cb:
        log_cb(f"下载完成，正在解压到 {target_dir} ...")
    if target_dir.exists():
        shutil.rmtree(target_dir)
    _safe_extract_zip(archive_path, target_dir)

    exe_path = _locate_executable(target_dir, spec.expected_exe)
    if exe_path is None:
        raise FileNotFoundError(f"解压完成但未在 {target_dir} 中找到 {spec.expected_exe}")

    if log_cb:
        log_cb(f"安装成功：{exe_path}")
    return exe_path.parent


def build_prepended_user_path(current_user_path: str, prepend_dirs: list[str]) -> str:
    """将指定 bin 目录前置到 User PATH，自动去重并保留全部已有路径（绝不删除已有项）。"""
    existing = [p.strip() for p in current_user_path.split(";") if p.strip()]
    new_list: list[str] = []
    seen: set[str] = set()

    for d in prepend_dirs:
        cleaned = str(Path(d)).rstrip("\\/")
        if not cleaned:
            continue
        key = os.path.normcase(os.path.normpath(cleaned))
        if key not in seen:
            seen.add(key)
            new_list.append(cleaned)

    for item in existing:
        key = os.path.normcase(os.path.normpath(os.path.expandvars(item.strip('"'))))
        if key not in seen:
            seen.add(key)
            new_list.append(item)

    return ";".join(new_list)


def set_user_path_via_dotnet(new_user_path: str) -> None:
    """通过 Windows .NET Environment API 更新当前用户 User PATH（绝不修改 Machine PATH）。"""
    env = os.environ.copy()
    env["STM32_TOOLBOX_NEW_USER_PATH"] = new_user_path
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "[System.Environment]::SetEnvironmentVariable('Path', $env:STM32_TOOLBOX_NEW_USER_PATH, 'User')",
    ]
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15.0,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"更新 User PATH 失败：{proc.stderr.strip() or proc.stdout.strip()}")
    # 同步刷新当前进程 PATH 以便本会话立即感知
    os.environ["PATH"] = new_user_path + ";" + os.environ.get("PATH", "")


def prepend_dirs_to_user_path(
    prepend_dirs: list[str],
    backup_mgr: BackupManager,
    current_path_reader: Callable[[], str] = get_raw_user_path,
    user_path_writer: Callable[[str], None] = set_user_path_via_dotnet,
) -> tuple[str, str]:
    """备份后将指定 bin 目录前置写入当前用户 User PATH，返回 (snapshot_id, new_user_path)。"""
    valid_dirs = [str(Path(d)) for d in prepend_dirs if str(d).strip()]
    if not valid_dirs:
        raise ValueError("未提供需要前置写入的目录")

    old_path = current_path_reader()
    snap = backup_mgr.backup_user_path(
        old_path,
        tag="user_path_prepend",
        description=f"前置写入 User PATH: {', '.join(valid_dirs)}",
    )
    new_path = build_prepended_user_path(old_path, valid_dirs)
    user_path_writer(new_path)
    return snap.snapshot_id, new_path


def download_svd_file(
    chip_model: str,
    install_root: Path | str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> Path:
    """从开源 cmsis-svd-data 拉取独立 .svd 文件并保存到 `<install_root>/svd/`。"""
    key = chip_model.strip().upper()
    if key in SVD_CATALOG:
        filename, rel_path = SVD_CATALOG[key]
    else:
        filename = f"{key}.svd" if not key.endswith(".SVD") else f"{key[:-4]}.svd"
        rel_path = f"data/STMicro/{filename}"

    svd_dir = Path(install_root) / "svd"
    dest = svd_dir / filename

    last_err: Optional[Exception] = None
    for tmpl in SVD_RAW_MIRRORS:
        url = tmpl.format(rel_path=rel_path)
        try:
            if log_cb:
                log_cb(f"正在拉取 SVD：{url}")
            download_file(url=url, dest_path=dest, proxy_url=proxy_url, progress_cb=progress_cb, timeout=20.0)
            head = dest.read_text(encoding="utf-8", errors="ignore")[:512]
            if "<device" not in head:
                dest.unlink(missing_ok=True)
                raise ValueError("下载内容非合法 CMSIS-SVD XML 文件")
            if log_cb:
                log_cb(f"SVD 保存成功：{dest}")
            return dest
        except Exception as exc:
            last_err = exc
            if log_cb:
                log_cb(f"镜像源失败，尝试备用源：{exc}")

    raise RuntimeError(f"下载 {chip_model} SVD 失败：{last_err}")


def download_and_install_keil_pack(
    pack_family: str,
    install_root: Path | str,
    cpackget_exe: str,
    proxy_url: str = "",
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
) -> tuple[Path, str]:
    """从 Arm 官方 GitHub Open-CMSIS-Pack 拉取 .pack 并通过 cpackget.exe 离线安装。"""
    info = KEIL_PACK_REPOS.get(pack_family)
    if not info:
        raise ValueError(f"不支持的 Pack 系列：{pack_family}")

    repos_to_try = [info["repo"]]
    if info.get("fallback_repo"):
        repos_to_try.append(info["fallback_repo"])

    tag = asset_name = download_url = ""
    last_err: Optional[Exception] = None
    for repo in repos_to_try:
        try:
            if log_cb:
                log_cb(f"正在查询 GitHub Pack 仓库 {repo} ...")
            tag, asset_name, download_url = resolve_github_release_asset(repo, ".pack", proxy_url=proxy_url)
            break
        except Exception as exc:
            last_err = exc
            if log_cb:
                log_cb(f"仓库 {repo} 查询失败：{exc}")

    if not download_url:
        raise RuntimeError(f"未能从 GitHub 镜像找到 {pack_family} 的 .pack 资产：{last_err}")

    packs_cache = Path(install_root) / "packs"
    pack_path = packs_cache / asset_name
    if log_cb:
        log_cb(f"发现 {tag} ({asset_name})，开始下载...")
    download_file(url=download_url, dest_path=pack_path, proxy_url=proxy_url, progress_cb=progress_cb)

    if not cpackget_exe or not Path(cpackget_exe).is_file():
        msg = f"已下载离线包到 {pack_path}，但未检测到 cpackget.exe，请手动双击或用 Keil Pack Installer 导入。"
        if log_cb:
            log_cb(msg)
        return pack_path, msg

    if log_cb:
        log_cb(f"调用 cpackget.exe 安装：{pack_path.name} ...")
    cmd = [cpackget_exe, "add", "--agree-embedded-license", str(pack_path)]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180.0,
        creationflags=CREATE_NO_WINDOW,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode != 0:
        raise RuntimeError(f"cpackget 安装失败（退出码 {proc.returncode}）：{output}")

    if log_cb:
        log_cb(f"Keil Pack 安装完成：{pack_path.name}")
    return pack_path, output or "安装成功"
