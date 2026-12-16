"""快照备份/回滚管理与 JSONC 容错读写模块。"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional


def strip_jsonc(text: str) -> str:
    """将 JSONC（含 // 注释、/* */ 注释及尾随逗号）转换为合法 JSON 文本。"""
    if text.startswith("\ufeff"):
        text = text[1:]

    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        # 单行注释 //
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue

        # 多行注释 /* ... */
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = i + 2 if i + 1 < n else n
            continue

        out.append(ch)
        i += 1

    no_comments = "".join(out)

    # 移除对象与数组末尾的尾随逗号（仅在字符串外部）
    cleaned: list[str] = []
    i = 0
    n = len(no_comments)
    in_string = False
    escape = False
    while i < n:
        ch = no_comments[i]
        if in_string:
            cleaned.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            cleaned.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < n and no_comments[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j < n and no_comments[j] in ("}", "]"):
                i += 1
                continue

        cleaned.append(ch)
        i += 1

    return "".join(cleaned)


def parse_jsonc(text: str, default: Any = None) -> Any:
    """容错解析 JSONC 文本；剥离注释后为空时返回 default（默认 {}）。"""
    stripped = strip_jsonc(text).strip()
    if not stripped:
        return {} if default is None else default
    return json.loads(stripped)


def read_jsonc_file(path: Path | str, default: Any = None) -> Any:
    """读取并解析 JSONC 文件；文件不存在或为空/纯注释时返回 default。"""
    p = Path(path)
    if not p.exists():
        return {} if default is None else default
    raw = p.read_text(encoding="utf-8-sig")
    if not raw.strip():
        return {} if default is None else default
    return parse_jsonc(raw, default=default)


def write_json_atomic(path: Path | str, data: Any, indent: int = 4) -> None:
    """原子写入格式化 JSON（UTF-8 无 BOM），防止写入中断损坏原配置。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = p.with_name(f".{p.name}.tmp.{os.getpid()}")
    content = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, p)


@dataclass
class BackupSnapshot:
    snapshot_id: str
    timestamp: str
    kind: str  # "file" | "user_path"
    tag: str
    target: str
    description: str
    existed: bool
    payload_file: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BackupManager:
    """管理 settings.json / keybindings.json / User PATH / 工程文件的时间戳快照与回滚。"""

    def __init__(self, backup_root: Path | str) -> None:
        self.backup_root = Path(backup_root)
        self.backup_root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _make_snapshot_id(tag: str) -> tuple[str, str]:
        now = datetime.now()
        ts = now.strftime("%Y-%m-%d %H:%M:%S")
        safe_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", tag).strip("_") or "snap"
        snap_id = f"{now.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{safe_tag}"
        return snap_id, ts

    def _allocate_snapshot_dir(self, tag: str) -> tuple[str, str, Path]:
        base_id, ts = self._make_snapshot_id(tag)
        snap_id = base_id
        snap_dir = self.backup_root / snap_id
        seq = 1
        while snap_dir.exists():
            snap_id = f"{base_id}_{seq}"
            snap_dir = self.backup_root / snap_id
            seq += 1
        snap_dir.mkdir(parents=True, exist_ok=False)
        return snap_id, ts, snap_dir

    def _safe_snapshot_dir(self, snapshot_id: str) -> Path:
        if not snapshot_id or "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
            raise ValueError(f"非法快照 ID：{snapshot_id}")
        root_resolved = self.backup_root.resolve()
        snap_dir = (root_resolved / snapshot_id).resolve()
        snap_dir.relative_to(root_resolved)
        return snap_dir

    def backup_file(
        self,
        target_path: Path | str,
        tag: str,
        description: str = "",
    ) -> BackupSnapshot:
        """原样字节备份目标文件；若目标文件尚不存在则记录 existed=False。"""
        target = Path(target_path).resolve()
        snap_id, ts, snap_dir = self._allocate_snapshot_dir(tag)

        existed = target.exists()
        payload_name = target.name if existed else ""
        if existed:
            shutil.copy2(target, snap_dir / payload_name)

        snap = BackupSnapshot(
            snapshot_id=snap_id,
            timestamp=ts,
            kind="file",
            tag=tag,
            target=str(target),
            description=description or f"备份文件 {target.name}",
            existed=existed,
            payload_file=payload_name,
        )
        write_json_atomic(snap_dir / "meta.json", snap.to_dict(), indent=2)
        return snap

    def backup_user_path(
        self,
        current_user_path: str,
        tag: str = "user_path",
        description: str = "备份当前用户 User PATH",
    ) -> BackupSnapshot:
        """备份当前用户 User PATH 原始字符串。"""
        snap_id, ts, snap_dir = self._allocate_snapshot_dir(tag)

        payload_name = "user_path.txt"
        (snap_dir / payload_name).write_text(current_user_path, encoding="utf-8")

        snap = BackupSnapshot(
            snapshot_id=snap_id,
            timestamp=ts,
            kind="user_path",
            tag=tag,
            target="USER_PATH",
            description=description,
            existed=True,
            payload_file=payload_name,
        )
        write_json_atomic(snap_dir / "meta.json", snap.to_dict(), indent=2)
        return snap

    def list_snapshots(self) -> list[BackupSnapshot]:
        """按时间倒序列出所有可用快照。"""
        if not self.backup_root.exists():
            return []
        snapshots: list[BackupSnapshot] = []
        for entry in self.backup_root.iterdir():
            if not entry.is_dir():
                continue
            meta_file = entry / "meta.json"
            if not meta_file.exists():
                continue
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
                snapshots.append(BackupSnapshot(**raw))
            except (OSError, ValueError, TypeError):
                continue
        snapshots.sort(key=lambda s: s.snapshot_id, reverse=True)
        return snapshots

    def get_snapshot(self, snapshot_id: str) -> Optional[BackupSnapshot]:
        try:
            snap_dir = self._safe_snapshot_dir(snapshot_id)
        except ValueError:
            return None
        meta_file = snap_dir / "meta.json"
        if not meta_file.exists():
            return None
        raw = json.loads(meta_file.read_text(encoding="utf-8"))
        return BackupSnapshot(**raw)

    def restore_snapshot(
        self,
        snapshot_id: str,
        user_path_writer: Optional[Callable[[str], None]] = None,
    ) -> str:
        """根据快照 ID 还原文件或 User PATH，返回结果说明。"""
        snap_dir = self._safe_snapshot_dir(snapshot_id)
        snap = self.get_snapshot(snapshot_id)
        if snap is None:
            raise FileNotFoundError(f"未找到快照：{snapshot_id}")
        if snap.kind == "file":
            target = Path(snap.target)
            if not snap.existed:
                if target.exists():
                    target.unlink()
                return f"已还原（删除新建文件）：{target}"
            src = snap_dir / snap.payload_file
            if not src.exists():
                raise FileNotFoundError(f"快照载荷缺失：{src}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            return f"已还原文件：{target}"

        if snap.kind == "user_path":
            src = snap_dir / snap.payload_file
            if not src.exists():
                raise FileNotFoundError(f"User PATH 快照载荷缺失：{src}")
            old_value = src.read_text(encoding="utf-8")
            if user_path_writer is None:
                raise RuntimeError("还原 User PATH 需要传入 user_path_writer 回调")
            user_path_writer(old_value)
            return f"已还原当前用户 User PATH（共 {len([x for x in old_value.split(';') if x.strip()])} 条路径）"

        raise ValueError(f"不支持的快照类型：{snap.kind}")
