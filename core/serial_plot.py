"""串口 / 无线 DAP / RTT 数据解析：把下位机打印的数据拆成曲线通道，供界面画图与导出 CSV。

支持的数据格式（与常用开源 / 免费上位机保持兼容，下位机代码不用改）：
- 逗号或空格分隔的数字：``1.0,2.5,-3`` 或 ``1.0 2.5 -3``，通道名为 ch0、ch1 ...；
- 带前缀的 CSV（VOFA+ FireWater 格式）：``data:1.0,2.5,-3``，前缀被忽略；
- 键值对：``yaw=12.3, pitch:-4.5 speed=100``，通道名取键名，可以只打印其中几项；
- JustFloat 二进制（VOFA+ JustFloat）：N 个小端 float32 + 帧尾 ``00 00 80 7F``。

数据来源由界面决定：USB 串口、TCP（windowsair/wireless-esp8266-dap 的 UART TCP Bridge 默认端口 1234，
ESP32 网络串口等），或 OpenOCD 的 RTT TCP 服务（见 rtt_openocd_command）。
"""

from __future__ import annotations

import csv
import math
import re
import struct
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

JUSTFLOAT_TAIL = b"\x00\x00\x80\x7f"
MAX_LINE = 4096  # 一行超过这个长度还没有换行，认为是乱码 / 二进制，直接丢弃

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_NUM_RE = re.compile(rf"^{_NUM}$")
_KV_RE = re.compile(rf"([A-Za-z_][\w.\[\]]*)\s*[:=]\s*({_NUM})(?![\w.])")  # 数字后紧跟字母（25.5C、0x1F）不当数据，避免读错值
_SPLIT_RE = re.compile(r"[,;\s\t]+")


@dataclass
class Sample:
    values: dict[str, float]


def _numbers(text: str) -> Optional[list[float]]:
    toks = [t for t in _SPLIT_RE.split(text.strip()) if t]
    if toks and all(_NUM_RE.match(t) for t in toks):
        return [float(t) for t in toks]
    return None


def parse_text_line(line: str) -> Optional[Sample]:
    """解析一行文本；不是数据行（普通日志）时返回 None。

    规则依次为：
    1. 整行都是数字 → ch0、ch1 ...；
    2. ``前缀:数字,数字,...``（两个及以上数字，VOFA+ FireWater）→ ch0、ch1 ...；
    3. 其余情况取出所有 ``名字=数字`` / ``名字:数字``，通道名用键名（``yaw:12.3`` 也走这里）。
    """
    s = line.strip()
    if not s:
        return None
    nums = _numbers(s)
    if nums is not None:
        return Sample({f"ch{i}": v for i, v in enumerate(nums)})
    head, sep, tail = s.partition(":")
    if sep and re.fullmatch(r"\s*[A-Za-z_]\w*\s*", head):
        nums = _numbers(tail)
        if nums is not None and len(nums) >= 2:
            return Sample({f"ch{i}": v for i, v in enumerate(nums)})
    pairs = _KV_RE.findall(s)
    if pairs:
        return Sample({k: float(v) for k, v in pairs})
    return None


class StreamParser:
    """按字节流增量解析：feed() 返回 (完整文本行, 数据样本)。

    mode = "text"：按换行切分文本；"justfloat"：按 VOFA+ JustFloat 帧尾切分二进制。
    """

    def __init__(self, mode: str = "text", encoding: str = "utf-8") -> None:
        if mode not in ("text", "justfloat"):
            raise ValueError(f"未知数据格式：{mode}")
        self.mode = mode
        self.encoding = encoding
        self._buf = bytearray()
        self.dropped_bytes = 0

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, data: bytes) -> tuple[list[str], list[Sample]]:
        self._buf += data
        return self._feed_justfloat() if self.mode == "justfloat" else self._feed_text()

    def _feed_text(self) -> tuple[list[str], list[Sample]]:
        lines: list[str] = []
        samples: list[Sample] = []
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                if len(self._buf) > MAX_LINE:
                    self.dropped_bytes += len(self._buf)
                    self._buf.clear()
                break
            raw = bytes(self._buf[:i]).rstrip(b"\r")
            del self._buf[: i + 1]
            text = raw.decode(self.encoding, errors="replace")
            lines.append(text)
            s = parse_text_line(text)
            if s is not None:
                samples.append(s)
        return lines, samples

    def _feed_justfloat(self) -> tuple[list[str], list[Sample]]:
        samples: list[Sample] = []
        while True:
            i = self._buf.find(JUSTFLOAT_TAIL)
            if i < 0:
                if len(self._buf) > MAX_LINE:
                    keep = self._buf[-3:]
                    self.dropped_bytes += len(self._buf) - 3
                    self._buf[:] = keep
                break
            frame = bytes(self._buf[:i])
            del self._buf[: i + len(JUSTFLOAT_TAIL)]
            if not frame or len(frame) % 4:
                self.dropped_bytes += len(frame)
                continue
            vals = struct.unpack(f"<{len(frame) // 4}f", frame)
            samples.append(Sample({f"ch{k}": float(v) for k, v in enumerate(vals)}))
        return [], samples


# ----------------------------------------------------------------------
# 通道缓存
# ----------------------------------------------------------------------
@dataclass
class Channel:
    name: str
    values: deque = field(default_factory=deque)
    visible: bool = True


class ChannelStore:
    """按样本序号对齐的多通道环形缓存；某个样本里没有的通道补 NaN（画图时断开）。"""

    def __init__(self, capacity: int = 2000) -> None:
        self.capacity = max(2, int(capacity))
        self.channels: dict[str, Channel] = {}
        self.x: deque = deque(maxlen=self.capacity)
        self.count = 0

    def set_capacity(self, capacity: int) -> None:
        capacity = max(2, int(capacity))
        if capacity == self.capacity:
            return
        self.capacity = capacity
        self.x = deque(self.x, maxlen=capacity)
        for ch in self.channels.values():
            ch.values = deque(ch.values, maxlen=capacity)

    def clear(self) -> None:
        self.channels.clear()
        self.x.clear()
        self.count = 0

    def add(self, samples: Iterable[Sample]) -> int:
        n = 0
        for s in samples:
            for name in s.values:
                if name not in self.channels:
                    pad = deque([math.nan] * len(self.x), maxlen=self.capacity)
                    self.channels[name] = Channel(name, pad)
            self.x.append(self.count)
            self.count += 1
            for name, ch in self.channels.items():
                ch.values.append(s.values.get(name, math.nan))
            n += 1
        return n

    def latest(self) -> dict[str, float]:
        return {n: (c.values[-1] if c.values else math.nan) for n, c in self.channels.items()}

    def y_range(self, only_visible: bool = True) -> tuple[float, float]:
        lo, hi = math.inf, -math.inf
        for c in self.channels.values():
            if only_visible and not c.visible:
                continue
            for v in c.values:
                if v == v:  # 不是 NaN
                    lo = min(lo, v)
                    hi = max(hi, v)
        if lo is math.inf:
            return -1.0, 1.0
        if lo == hi:
            pad = abs(lo) * 0.1 or 1.0
            return lo - pad, hi + pad
        pad = (hi - lo) * 0.05
        return lo - pad, hi + pad

    def export_csv(self, path: Path | str) -> int:
        names = list(self.channels)
        rows = 0
        with open(path, "w", newline="", encoding="utf-8-sig") as fp:
            w = csv.writer(fp)
            w.writerow(["index", *names])
            for i, x in enumerate(self.x):
                row = [x]
                for n in names:
                    v = self.channels[n].values[i]
                    row.append("" if v != v else repr(v))
                w.writerow(row)
                rows += 1
        return rows


# ----------------------------------------------------------------------
# RTT（经 OpenOCD）
# ----------------------------------------------------------------------
_NM_LINE = re.compile(r"^([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+\w\s+_SEGGER_RTT$", re.M)


def find_rtt_control_block(elf_path: Path | str, nm_exe: str) -> tuple[int, int]:
    """用 nm -S 在 ELF 里找 _SEGGER_RTT 控制块：返回 (地址, 大小)。找不到时抛 ValueError。"""
    from core.proc import run_process

    r = run_process([nm_exe, "-S", str(elf_path)], timeout=30)
    if r.returncode != 0:
        raise ValueError(f"nm 执行失败：{(r.stderr or r.stdout).strip()[:200]}")
    m = _NM_LINE.search(r.stdout)
    if not m:
        raise ValueError("ELF 里没有 _SEGGER_RTT 符号：固件没有编译 SEGGER RTT（HPM 在 CMakeLists 里 set(CONFIG_SEGGER_RTT 1)，STM32 加入 SEGGER_RTT.c）")
    return int(m.group(1), 16), max(int(m.group(2), 16), 0x18)


def rtt_openocd_command(
    base_cmd: list[str],
    address: int,
    size: int,
    port: int = 19021,
    channel: int = 0,
    riscv: bool = False,
) -> list[str]:
    """在 OpenOCD 基本命令（-s/-f ...）后追加 RTT 启动命令：开 TCP 服务把 RTT 通道 channel 转成 port 端口。

    RISC-V（HPM）需要芯片运行时也能读内存，先让 OpenOCD 走系统总线（sysbus）访问；
    不复位、不暂停芯片，程序照常运行。
    """
    # 不开 GDB / telnet / tcl 端口：VS Code 里正在调试时也不会端口冲突（但同一个下载器同一时间只能被一个 OpenOCD 打开）
    cmds = ["gdb_port disabled", "telnet_port disabled", "tcl_port disabled"]
    if riscv:
        cmds.append("riscv set_mem_access sysbus progbuf abstract")
    cmds += [
        "init",
        f'rtt setup 0x{address:08x} {size} "SEGGER RTT"',
        "rtt start",
        f"rtt server start {int(port)} {int(channel)}",
    ]
    return [*base_cmd, "-c", "; ".join(cmds)]


__all__ = [
    "JUSTFLOAT_TAIL",
    "Channel",
    "ChannelStore",
    "Sample",
    "StreamParser",
    "find_rtt_control_block",
    "parse_text_line",
    "rtt_openocd_command",
]
