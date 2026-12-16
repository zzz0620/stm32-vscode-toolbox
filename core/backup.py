"""快照备份 / 回滚管理。

- 文件快照保存原始字节，目标原本不存在时记录 ``existed=False``；
- User PATH 快照同时保存原字符串与注册表值类型（REG_SZ / REG_EXPAND_SZ），还原时按原类型写回；
- 每次还原前先给「当前状态」再拍一张快照，还原本身也可以撤销；
- 支持只读挂载旧版本遗留的备份目录（例如程序目录下的 ``backups/``），列表与还原均可用。
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# 兼容旧调用方：JSONC 工具函数迁移到 core.jsonc，此处继续导出
from core.jsonc import parse_jsonc, read_jsonc_file, strip_jsonc, write_json_atomic  # noqa: F401

UserPathReader = Callable[[], tuple[str, int]]
UserPathWriter = Callable[[str, int], None]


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
    value_type: int = 0  # 仅 user_path：注册表值类型（0 表示旧版快照未记录）
    root: str = ""  # 运行时字段：快照所在备份根目录（不写入 meta.json）

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("root", None)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any], root: str = "") -> "BackupSnapshot":
        allowed = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in allowed and k != "root"}
        snap = cls(**data)
        snap.root = root
        return snap


@dataclass
class RestorePlan:
    """还原前给界面展示的「将会发生什么」。"""

    action: str  # "overwrite" | "delete" | "noop" | "user_path"
    message: str


class BackupManager:
    """管理 settings.json / keybindings.json / User PATH / 工程文件的时间戳快照与回滚。"""

    def __init__(self, backup_root: Path | str, legacy_roots: Optional[Iterable[Path | str]] = None) -> None:
        self.backup_root = Path(backup_root)
        self.backup_root.mkdir(parents=True, exist_ok=True)
        primary = self.backup_root.resolve()
        self.legacy_roots: list[Path] = []
        for r in legacy_roots or []:
            rp = Path(r)
            if rp.is_dir() and rp.resolve() != primary:
                self.legacy_roots.append(rp)

    # ------------------------------------------------------------------
    @property
    def all_roots(self) -> list[Path]:
        return [self.backup_root, *self.legacy_roots]

    @staticmethod
    def _make_snapshot_id(tag: str) -> tuple[str, str]:
        now = datetime.now()
        ts = now.strftime("%Y-%m-%d %H:%M:%S")
        safe_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", tag).strip("_") or "snap"
        snap_id = f"{now.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{safe_tag}"
        return snap_id, ts

    def _allocate_snapshot_dir(self, tag: str) -> tuple[str, str, Path]:
        base_id, ts = self._make_snapshot_id(tag)
        seq = 0
        while True:
            snap_id = base_id if seq == 0 else f"{base_id}_{seq}"
            snap_dir = self.backup_root / snap_id
            try:
                snap_dir.mkdir(parents=True, exist_ok=False)
                return snap_id, ts, snap_dir
            except FileExistsError:
                seq += 1

    @staticmethod
    def _validate_id(snapshot_id: str) -> None:
        if not snapshot_id or "/" in snapshot_id or "\\" in snapshot_id or ".." in snapshot_id:
            raise ValueError(f"非法快照 ID：{snapshot_id}")

    def _snapshot_dir_in(self, root: Path, snapshot_id: str) -> Path:
        root_resolved = root.resolve()
        snap_dir = (root_resolved / snapshot_id).resolve()
        snap_dir.relative_to(root_resolved)
        return snap_dir

    def _find_snapshot_dir(self, snapshot_id: str) -> Optional[Path]:
        self._validate_id(snapshot_id)
        for root in self.all_roots:
            d = self._snapshot_dir_in(root, snapshot_id)
            if (d / "meta.json").is_file():
                return d
        return None

    def _write_meta(self, snap_dir: Path, snap: BackupSnapshot) -> None:
        write_json_atomic(snap_dir / "meta.json", snap.to_dict(), indent=2)

    # ------------------------------------------------------------------
    def backup_file(self, target_path: Path | str, tag: str, description: str = "") -> BackupSnapshot:
        """原样字节备份目标文件；若目标文件尚不存在则记录 existed=False。"""
        target = Path(target_path).resolve()
        if target.exists() and not target.is_file():
            raise IsADirectoryError(f"备份目标不是文件：{target}")
        snap_id, ts, snap_dir = self._allocate_snapshot_dir(tag)

        existed = target.is_file()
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
            root=str(self.backup_root),
        )
        self._write_meta(snap_dir, snap)
        return snap

    def backup_user_path(
        self,
        current_user_path: str,
        value_type: int = 0,
        tag: str = "user_path",
        description: str = "备份当前用户 User PATH",
    ) -> BackupSnapshot:
        """备份当前用户 User PATH 原始字符串及其注册表值类型。"""
        snap_id, ts, snap_dir = self._allocate_snapshot_dir(tag)
        payload_name = "user_path.txt"
        (snap_dir / payload_name).write_bytes(current_user_path.encode("utf-8"))

        snap = BackupSnapshot(
            snapshot_id=snap_id,
            timestamp=ts,
            kind="user_path",
            tag=tag,
            target="USER_PATH",
            description=description,
            existed=True,
            payload_file=payload_name,
            value_type=int(value_type or 0),
            root=str(self.backup_root),
        )
        self._write_meta(snap_dir, snap)
        return snap

    # ------------------------------------------------------------------
    def list_snapshots(self) -> list[BackupSnapshot]:
        """按时间倒序列出所有可用快照（含旧版遗留备份目录）。"""
        snapshots: list[BackupSnapshot] = []
        seen: set[str] = set()
        for root in self.all_roots:
            if not root.is_dir():
                continue
            for entry in root.iterdir():
                meta_file = entry / "meta.json"
                if not entry.is_dir() or not meta_file.is_file() or entry.name in seen:
                    continue
                try:
                    raw = json.loads(meta_file.read_text(encoding="utf-8"))
                    snapshots.append(BackupSnapshot.from_dict(raw, root=str(root)))
                    seen.add(entry.name)
                except (OSError, ValueError, TypeError):
                    continue
        snapshots.sort(key=lambda s: s.snapshot_id, reverse=True)
        return snapshots

    def get_snapshot(self, snapshot_id: str) -> Optional[BackupSnapshot]:
        try:
            snap_dir = self._find_snapshot_dir(snapshot_id)
        except ValueError:
            return None
        if snap_dir is None:
            return None
        raw = json.loads((snap_dir / "meta.json").read_text(encoding="utf-8"))
        return BackupSnapshot.from_dict(raw, root=str(snap_dir.parent))

    def describe_restore(self, snapshot_id: str) -> RestorePlan:
        """只读描述还原动作，供确认对话框明确告知「会删除文件」还是「会覆盖文件」。"""
        snap = self.get_snapshot(snapshot_id)
        if snap is None:
            raise FileNotFoundError(f"未找到快照：{snapshot_id}")
        if snap.kind == "user_path":
            return RestorePlan("user_path", "将把当前用户 User PATH 改回快照中的值（当前值会先另存一张快照）。")
        target = Path(snap.target)
        if not snap.existed:
            if target.exists():
                return RestorePlan(
                    "delete",
                    f"该快照记录的是「工具箱创建此文件之前」的状态，还原将【删除】当前文件：\n{target}\n（删除前会先另存一张快照，可再次还原）",
                )
            return RestorePlan("noop", f"目标文件当前已不存在，无需还原：{target}")
        return RestorePlan("overwrite", f"将用快照内容覆盖当前文件：\n{target}\n（覆盖前会先另存一张快照）")

    def restore_snapshot(
        self,
        snapshot_id: str,
        user_path_writer: Optional[UserPathWriter] = None,
        user_path_reader: Optional[UserPathReader] = None,
    ) -> str:
        """根据快照 ID 还原文件或 User PATH；还原前自动为当前状态拍快照，返回结果说明。"""
        snap_dir = self._find_snapshot_dir(snapshot_id)
        if snap_dir is None:
            raise FileNotFoundError(f"未找到快照：{snapshot_id}")
        snap = self.get_snapshot(snapshot_id)
        assert snap is not None

        if snap.kind == "file":
            target = Path(snap.target)
            if not snap.existed:
                if not target.exists():
                    return f"无需还原：目标文件已不存在 {target}"
                pre = self.backup_file(target, tag=f"pre_restore_{snap.tag}", description=f"还原 {snapshot_id} 前自动保存当前文件")
                target.unlink()
                return f"已还原（删除工具箱新建的文件）：{target}；删除前状态已存为快照 {pre.snapshot_id}"
            src = snap_dir / snap.payload_file
            if not src.is_file():
                raise FileNotFoundError(f"快照载荷缺失：{src}")
            pre = self.backup_file(target, tag=f"pre_restore_{snap.tag}", description=f"还原 {snapshot_id} 前自动保存当前文件")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            return f"已还原文件：{target}；还原前状态已存为快照 {pre.snapshot_id}"

        if snap.kind == "user_path":
            src = snap_dir / snap.payload_file
            if not src.is_file():
                raise FileNotFoundError(f"User PATH 快照载荷缺失：{src}")
            if user_path_writer is None:
                raise RuntimeError("还原 User PATH 需要传入 user_path_writer 回调")
            old_value = src.read_bytes().decode("utf-8")
            pre_note = ""
            if user_path_reader is not None:
                cur_value, cur_type = user_path_reader()
                pre = self.backup_user_path(cur_value, cur_type, tag="pre_restore_user_path", description=f"还原 {snapshot_id} 前自动保存当前 User PATH")
                pre_note = f"；还原前状态已存为快照 {pre.snapshot_id}"
            # 旧版快照未记录值类型：统一按 REG_EXPAND_SZ 写回，保证 %VAR% 条目可展开
            value_type = snap.value_type or 2
            user_path_writer(old_value, value_type)
            count = len([x for x in old_value.split(";") if x.strip()])
            return f"已还原当前用户 User PATH（共 {count} 条路径）{pre_note}"

        raise ValueError(f"不支持的快照类型：{snap.kind}")
