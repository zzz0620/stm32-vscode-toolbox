"""保持原换行风格与原始字节的原子文本读写工具。

设计要点：
1. 以 ``surrogateescape`` 解码，GBK 注释等非 UTF-8 字节可原样写回，绝不因编码问题破坏文件；
2. 记录原文件换行风格（CRLF / LF），修改后按原风格写回，避免整文件换行被改写；
3. 先写同目录临时文件再 ``os.replace``，防止写入中断损坏原文件。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path


def read_text_keep_newline(path: Path | str) -> tuple[str, str]:
    """读取文本并返回 (统一为 LF 的文本, 原换行符)。"""
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8", errors="surrogateescape")
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), newline


def write_text_atomic(path: Path | str, text: str, newline: str = "\n") -> None:
    """按指定换行风格原子写入文本（UTF-8，保留无法解码的原始字节）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace("\r\n", "\n")
    if newline != "\n":
        data = data.replace("\n", newline)
    payload = data.encode("utf-8", errors="surrogateescape")
    tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def append_line_if_missing(path: Path | str, line: str) -> bool:
    """若文本文件中不存在完全相同的一行则追加，返回是否发生写入（保留原换行风格）。"""
    p = Path(path)
    if p.is_file():
        text, newline = read_text_keep_newline(p)
    else:
        text, newline = "", "\n"
    if line.strip() in {ln.strip() for ln in text.splitlines()}:
        return False
    prefix = "" if (not text or text.endswith("\n")) else "\n"
    write_text_atomic(p, text + prefix + line + "\n", newline=newline)
    return True
