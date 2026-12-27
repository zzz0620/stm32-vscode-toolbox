"""ELF 内存占用分析、STM32H7 链接脚本 .ram_d2 体检/修补与 DTCMRAM DMA 风险审计。"""

from __future__ import annotations

import re
import shutil
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.backup import BackupManager
from core.proc import CancelToken, run_process
from core.textio import read_text_keep_newline, write_text_atomic

EM_ARM = 0x28
EM_RISCV = 0xF3

RAM_D2_SECTION_SNIPPET = """
  /* D2 域 SRAM (0x30000000)，供 DMA1/DMA2 外设缓冲使用（DMA1 无法访问 DTCMRAM） */
  .ram_d2 (NOLOAD) : ALIGN(32)
  {
    *(.ram_d2)
    *(.ram_d2*)
  } >RAM_D2
"""

DMA_NAME_PATTERN = re.compile(
    r"(dma|buf|buffer|frame|fb_|_fb|lcd|spi|uart|usart|adc|dac|i2c|can|eth|rx|tx|ring|fifo|pool)",
    re.IGNORECASE,
)


# ----------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------
@dataclass
class ElfHeaderInfo:
    machine: int
    is_64bit: bool
    big_endian: bool

    @property
    def arch(self) -> str:
        if self.machine == EM_ARM:
            return "ARM"
        if self.machine == EM_RISCV:
            return "RISC-V"
        return f"未知架构(e_machine=0x{self.machine:X})"


@dataclass
class H7LinkerCheckResult:
    ld_path: str
    is_h7: bool
    has_ram_d2_memory: bool
    has_ram_d2_section: bool
    message: str


@dataclass
class ElfSymbolRisk:
    name: str
    address: int
    size: int
    region: str
    risk_level: str  # "HIGH" | "INFO"
    reason: str


@dataclass
class ElfDmaAuditResult:
    elf_path: str
    total_symbols: int
    dtcm_risks: list[ElfSymbolRisk] = field(default_factory=list)
    ram_d2_buffers: list[ElfSymbolRisk] = field(default_factory=list)
    summary: str = ""
    advice: str = ""


@dataclass
class MemoryRegionUsage:
    name: str
    origin: int
    length: int
    used: int
    pct: float


@dataclass
class TopSymbolItem:
    name: str
    kind: str
    address: int
    size: int
    region: str


@dataclass
class ElfMemoryReport:
    elf_path: str
    arch: str
    text_bytes: int
    data_bytes: int
    bss_bytes: int
    regions: list[MemoryRegionUsage] = field(default_factory=list)
    top_symbols: list[TopSymbolItem] = field(default_factory=list)
    summary: str = ""
    ld_path: str = ""
    is_h7_layout: bool = False


# ----------------------------------------------------------------------
# ELF 头
# ----------------------------------------------------------------------
def read_elf_header(elf_path: Path | str) -> ElfHeaderInfo:
    """只读取前 20 字节解析 e_machine（按 EI_DATA 处理大小端，兼容 ELF32/ELF64）。"""
    with Path(elf_path).open("rb") as fp:
        head = fp.read(20)
    if len(head) < 20 or head[:4] != b"\x7fELF":
        raise ValueError(f"不是有效的 ELF 文件：{elf_path}")
    ei_class, ei_data = head[4], head[5]
    if ei_class not in (1, 2) or ei_data not in (1, 2):
        raise ValueError(f"ELF 头损坏（EI_CLASS={ei_class}, EI_DATA={ei_data}）：{elf_path}")
    big = ei_data == 2
    machine = struct.unpack(">H" if big else "<H", head[18:20])[0]
    return ElfHeaderInfo(machine=machine, is_64bit=ei_class == 2, big_endian=big)


def resolve_binutils_for_elf(
    elf_path: Path | str,
    arm_bin_dirs: list[str],
    riscv_nm_candidates: list[tuple[str, str]],
) -> tuple[str, str, str]:
    """按 ELF 架构挑选 nm/size：返回 (nm, size, arch)；找不到对应架构工具时抛出带原因的异常。"""
    info = read_elf_header(elf_path)
    if info.machine == EM_RISCV:
        for nm, sz in riscv_nm_candidates:
            if nm and Path(nm).is_file():
                return nm, sz if sz and Path(sz).is_file() else "", info.arch
        found = shutil.which("riscv32-unknown-elf-nm")
        if found:
            sz = shutil.which("riscv32-unknown-elf-size") or ""
            return found, sz, info.arch
        raise FileNotFoundError("这是 RISC-V ELF，但未找到 riscv32-unknown-elf-nm：请先在「先楫 HPM 工程」页选择 sdk_env。")
    if info.machine == EM_ARM:
        for d in arm_bin_dirs:
            if not d:
                continue
            nm = Path(d) / "arm-none-eabi-nm.exe"
            if nm.is_file():
                sz = Path(d) / "arm-none-eabi-size.exe"
                return str(nm), str(sz) if sz.is_file() else "", info.arch
        found = shutil.which("arm-none-eabi-nm")
        if found:
            return found, shutil.which("arm-none-eabi-size") or "", info.arch
        raise FileNotFoundError("这是 ARM ELF，但未找到 arm-none-eabi-nm：请在「VS Code 设置」页填写 arm-none-eabi bin 目录。")
    raise ValueError(f"不支持的 ELF 架构：{info.arch}")


# ----------------------------------------------------------------------
# 链接脚本
# ----------------------------------------------------------------------
def _blank_comments(text: str) -> str:
    """把 /* */ 与 // 注释替换为等长空白（保留下标位置，便于原位修改）。"""
    out = list(text)
    i, n = 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            i += 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        i += 1
    return "".join(out)


def _find_block(code: str, keyword: str) -> Optional[tuple[int, int]]:
    """返回 keyword { ... } 的 (左花括号下标, 右花括号下标)。"""
    m = re.search(rf"\b{keyword}\b\s*\{{", code)
    if not m:
        return None
    open_idx = m.end() - 1
    depth = 0
    for i in range(open_idx, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return open_idx, i
    return None


def pick_linker_script(directory: Path | str, prefer_keyword: str = "") -> Optional[Path]:
    """在目录中选择链接脚本：优先 *_FLASH.ld，排除 *_RAM.ld（CubeMX H7 工程两者并存）。"""
    d = Path(directory)
    if not d.is_dir():
        return None
    lds = sorted(d.glob("*.ld"))
    if not lds:
        return None

    def _score(p: Path) -> tuple[int, int, str]:
        up = p.name.upper()
        return (
            0 if "FLASH" in up else (2 if "RAM" in up else 1),
            0 if prefer_keyword and prefer_keyword.upper() in up else 1,
            up,
        )

    return sorted(lds, key=_score)[0]


def inspect_h7_linker_script(ld_path: Path | str) -> H7LinkerCheckResult:
    """检测 STM32H7 链接脚本是否包含 .ram_d2 >RAM_D2 段（忽略注释中的同名文本）。"""
    p = Path(ld_path)
    if not p.is_file():
        return H7LinkerCheckResult(str(p), False, False, False, f"未找到链接脚本：{p}")

    text, _ = read_text_keep_newline(p)
    code = _blank_comments(text)
    mem = _find_block(code, "MEMORY")
    mem_text = code[mem[0]:mem[1]] if mem else ""
    is_h7 = bool(re.search(r"\bDTCMRAM\b", mem_text)) or bool(re.search(r"STM32H7", text, re.IGNORECASE))
    has_ram_d2_mem = bool(re.search(r"\bRAM_D2\b\s*(?:\([^)]*\))?\s*:", mem_text))
    sec = _find_block(code, "SECTIONS")
    sec_text = code[sec[0]:sec[1]] if sec else ""
    has_ram_d2_sec = bool(re.search(r"\.ram_d2\b[^{}]*\{[^{}]*\}\s*>\s*RAM_D2\b", sec_text))

    if not is_h7:
        msg = "当前链接脚本非 STM32H7 系列（MEMORY 中未见 DTCMRAM）。"
    elif not has_ram_d2_mem:
        msg = "STM32H7 脚本中未定义 RAM_D2 内存区，请核对 CubeMX 芯片型号。"
    elif has_ram_d2_sec:
        msg = "已通过：包含 .ram_d2 >RAM_D2 段，DMA1/DMA2 外设缓冲可安全放置。"
    else:
        msg = "缺失 .ram_d2 >RAM_D2 段！DMA1/DMA2 无法访问 DTCMRAM (0x2000xxxx)，建议一键补入。"
    return H7LinkerCheckResult(str(p), is_h7, has_ram_d2_mem, has_ram_d2_sec, msg)


def patch_h7_linker_script(ld_path: Path | str, backup_mgr: Optional[BackupManager] = None) -> tuple[bool, str]:
    """向 STM32H7 链接脚本 SECTIONS 块补入 ``.ram_d2 >RAM_D2`` 段（幂等，保留原换行与注释）。"""
    check = inspect_h7_linker_script(ld_path)
    if not check.is_h7 or not check.has_ram_d2_memory:
        return False, check.message
    if check.has_ram_d2_section:
        return False, "无需修补：脚本已包含 .ram_d2 >RAM_D2 段。"

    p = Path(ld_path)
    text, newline = read_text_keep_newline(p)
    code = _blank_comments(text)
    sec = _find_block(code, "SECTIONS")
    if sec is None:
        return False, "链接脚本结构异常：未找到 SECTIONS { } 块，未做任何修改。"
    open_idx, close_idx = sec
    m = re.search(r"/DISCARD/", code[open_idx:close_idx])
    if m:
        insert_pos = open_idx + m.start()
        insert_pos = text.rfind("\n", 0, insert_pos) + 1
    else:
        insert_pos = text.rfind("\n", 0, close_idx) + 1
    new_text = text[:insert_pos] + RAM_D2_SECTION_SNIPPET.lstrip("\n") + "\n" + text[insert_pos:]

    if backup_mgr is not None:
        backup_mgr.backup_file(p, tag="h7_ld_patch", description=f"补入 .ram_d2 前备份 {p.name}")
    write_text_atomic(p, new_text, newline=newline)
    if not inspect_h7_linker_script(p).has_ram_d2_section:
        return False, "补入后复检未通过，请从备份页还原并手动检查链接脚本。"
    return True, f"已向 {p.name} 的 SECTIONS 补入 .ram_d2 (NOLOAD) : ALIGN(32) >RAM_D2 段。"


def _parse_size_token(token: str) -> int:
    t = token.strip().upper()
    mult = 1
    if t.endswith("K"):
        mult, t = 1024, t[:-1]
    elif t.endswith("M"):
        mult, t = 1024 * 1024, t[:-1]
    return int(t, 0) * mult


def _eval_length(expr: str) -> int:
    """解析 LENGTH 表达式（支持 128K、2M - 64K、0x20000 + 4K 这类加减组合）。"""
    total = 0
    for sign, tok in re.findall(r"([+-]?)\s*([0-9A-Fa-fxX]+[KkMm]?)", expr):
        val = _parse_size_token(tok)
        total = total - val if sign == "-" else total + val
    return total


def parse_ld_memory_regions(ld_path: Path | str) -> list[tuple[str, int, int]]:
    """解析链接脚本 MEMORY { ... } 块，返回 [(区段名, origin, length_bytes)]（忽略注释）。"""
    p = Path(ld_path)
    if not p.is_file():
        return []
    text, _ = read_text_keep_newline(p)
    code = _blank_comments(text)
    blk = _find_block(code, "MEMORY")
    if blk is None:
        return []
    body = code[blk[0] + 1:blk[1]]
    line_re = re.compile(
        r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^)]*\))?\s*:\s*(?:ORIGIN|org|o)\s*=\s*([^,]+?)\s*,\s*(?:LENGTH|len|l)\s*=\s*([^\n;]+)",
        re.IGNORECASE,
    )
    regions: list[tuple[str, int, int]] = []
    for m in line_re.finditer(body):
        try:
            origin = _parse_size_token(m.group(2))
            length = _eval_length(m.group(3))
        except ValueError:
            continue
        if length > 0:
            regions.append((m.group(1), origin, length))
    return regions


# ----------------------------------------------------------------------
# ELF 分析
# ----------------------------------------------------------------------
def _classify_h7_region(addr: int) -> str:
    if 0x20000000 <= addr < 0x20020000:
        return "DTCMRAM"
    if 0x24000000 <= addr < 0x24100000:
        return "AXI_SRAM"
    if 0x30000000 <= addr < 0x30048000:
        return "RAM_D2"
    if 0x38000000 <= addr < 0x38010000:
        return "RAM_D3"
    return "OTHER"


def _run_nm(nm_path: str, elf: Path, extra: list[str], cancel: Optional[CancelToken]) -> str:
    res = run_process([nm_path, "-S", "--size-sort", *extra, str(elf)], timeout=30.0, cancel=cancel)
    if res.returncode != 0:
        raise RuntimeError(f"nm 解析失败：{res.stderr.strip() or res.stdout.strip()}")
    return res.stdout


def analyze_elf_dma_risks(elf_path: Path | str, nm_path: str, cancel: Optional[CancelToken] = None) -> ElfDmaAuditResult:
    """解析 ARM ELF 符号表，筛查误落 STM32H7 DTCMRAM (0x2000xxxx) 的疑似 DMA 缓冲（仅适用于 H7）。"""
    elf = Path(elf_path)
    if not elf.is_file():
        raise FileNotFoundError(f"未找到 ELF 文件：{elf}")
    if not nm_path or not Path(nm_path).is_file():
        raise FileNotFoundError(f"未找到 arm-none-eabi-nm：{nm_path}")

    out = _run_nm(nm_path, elf, [], cancel)
    dtcm_risks: list[ElfSymbolRisk] = []
    ram_d2_buffers: list[ElfSymbolRisk] = []
    total = 0
    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        try:
            addr = int(parts[0], 16)
            size = int(parts[1], 16)
        except ValueError:
            continue
        sym_type, sym_name = parts[2], parts[3]
        total += 1
        if sym_type.lower() not in ("b", "d", "g", "s", "c"):
            continue
        region = _classify_h7_region(addr)
        is_dma_like = bool(DMA_NAME_PATTERN.search(sym_name))
        if region == "RAM_D2":
            ram_d2_buffers.append(ElfSymbolRisk(sym_name, addr, size, region, "INFO", "已位于 RAM_D2（DMA1/DMA2 可访问，仍需注意 32B 对齐与 D-Cache 维护）"))
        elif region == "DTCMRAM" and (is_dma_like or size >= 256):
            reason = (
                "名称命中 DMA/外设缓冲关键字且位于 DTCMRAM (0x2000xxxx)"
                if is_dma_like
                else f"位于 DTCMRAM 的较大数据缓冲（{size} B），若供 DMA 传输将导致 TEIF/数据错乱"
            )
            dtcm_risks.append(ElfSymbolRisk(sym_name, addr, size, region, "HIGH" if is_dma_like else "INFO", reason))

    dtcm_risks.sort(key=lambda r: (0 if r.risk_level == "HIGH" else 1, -r.size))
    ram_d2_buffers.sort(key=lambda r: -r.size)
    high_cnt = sum(1 for r in dtcm_risks if r.risk_level == "HIGH")
    summary = (
        f"已解析 {total} 个符号：发现 {high_cnt} 个高风险疑似 DMA 缓冲误落 DTCMRAM，"
        f"{len(dtcm_risks) - high_cnt} 个大数组位于 DTCMRAM，{len(ram_d2_buffers)} 个缓冲已正确位于 RAM_D2。"
    )
    advice = (
        "修复建议：\n"
        "1. 供 DMA1/DMA2 使用的缓冲请添加 `__attribute__((section(\".ram_d2\"), aligned(32)))`；\n"
        "2. 若已开启 Cortex-M7 D-Cache：DMA 发送前调用 `SCB_CleanDCache_by_Addr()`，"
        "DMA 接收完成后调用 `SCB_InvalidateDCache_by_Addr()`（地址与长度均按 32 字节对齐），"
        "或在 MPU 中将 RAM_D2 配置为 Non-Cacheable。"
    )
    return ElfDmaAuditResult(str(elf), total, dtcm_risks, ram_d2_buffers, summary, advice)


_KIND_MAP = {
    "t": "代码(Text)",
    "w": "代码(Weak)",
    "r": "常量(Rodata)",
    "d": "数据(Data)",
    "b": "未初始化(BSS)",
    "g": "小数据(RAM)",
    "s": "小BSS(RAM)",
    "c": "全局(Common)",
}


def analyze_elf_memory_usage(
    elf_path: Path | str,
    nm_path: str,
    size_path: str = "",
    ld_path: str = "",
    top_n: int = 25,
    cancel: Optional[CancelToken] = None,
) -> ElfMemoryReport:
    """ARM / RISC-V ELF 的 Flash/RAM 占用率与 Top N 最大符号排行（架构以 ELF 头为准）。"""
    elf = Path(elf_path)
    if not elf.is_file():
        raise FileNotFoundError(f"未找到 ELF 文件：{elf}")
    if not nm_path or not Path(nm_path).is_file():
        raise FileNotFoundError(f"未找到 nm 工具：{nm_path}")

    header = read_elf_header(elf)
    arch = header.arch
    nm_exe = Path(nm_path)
    if not size_path:
        guessed = nm_exe.with_name(nm_exe.name.replace("-nm", "-size"))
        if guessed.is_file():
            size_path = str(guessed)

    text_b = data_b = bss_b = 0
    if size_path and Path(size_path).is_file():
        res = run_process([size_path, str(elf)], timeout=15.0, cancel=cancel)
        if res.returncode == 0:
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if len(lines) >= 2:
                cols = lines[1].split()
                if len(cols) >= 3 and all(c.isdigit() for c in cols[:3]):
                    text_b, data_b, bss_b = int(cols[0]), int(cols[1]), int(cols[2])

    chosen_ld: Optional[Path] = Path(ld_path) if ld_path and Path(ld_path).is_file() else None
    if chosen_ld is None:
        for parent in (elf.parent, elf.parent.parent, elf.parent.parent.parent):
            chosen_ld = pick_linker_script(parent)
            if chosen_ld is not None:
                break
    raw_regions = parse_ld_memory_regions(chosen_ld) if chosen_ld else []
    region_names = {r[0].upper() for r in raw_regions}
    is_h7 = header.machine == EM_ARM and ("DTCMRAM" in region_names or "RAM_D2" in region_names)

    out = _run_nm(str(nm_exe), elf, ["-r"], cancel)
    region_used: dict[str, int] = {r[0]: 0 for r in raw_regions}
    top_symbols: list[TopSymbolItem] = []

    def _find_region(addr: int) -> str:
        for rname, rorg, rlen in raw_regions:
            if rorg <= addr < rorg + rlen:
                return rname
        if header.machine == EM_ARM:
            if 0x08000000 <= addr < 0x09000000:
                return "FLASH"
            return _classify_h7_region(addr) if is_h7 else "OTHER"
        return "MEM"

    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        try:
            addr = int(parts[0], 16)
            sz = int(parts[1], 16)
        except ValueError:
            continue
        if sz <= 0:
            continue
        stype, sname = parts[2].lower(), parts[3]
        reg = _find_region(addr)
        if reg in region_used:
            region_used[reg] += sz
        if len(top_symbols) < top_n:
            top_symbols.append(TopSymbolItem(sname, _KIND_MAP.get(stype, stype.upper()), addr, sz, reg))

    region_usages: list[MemoryRegionUsage] = []
    for rname, rorg, rlen in raw_regions:
        used = region_used.get(rname, 0)
        if rname.upper() in ("FLASH", "XPI0", "ROM") and (text_b + data_b) > used:
            used = text_b + data_b
        pct = min(100.0, round(used * 100.0 / rlen, 2)) if rlen > 0 else 0.0
        region_usages.append(MemoryRegionUsage(rname, rorg, rlen, used, pct))

    ld_note = f"（链接脚本：{chosen_ld.name}）" if chosen_ld else "（未找到链接脚本，未计算占用率）"
    summary = (
        f"[{arch}] Flash(text+data) = {(text_b + data_b) / 1024.0:.2f} KB ({text_b + data_b} B) | "
        f"RAM(data+bss) = {(data_b + bss_b) / 1024.0:.2f} KB ({data_b + bss_b} B) | "
        f"已识别 {len(region_usages)} 个存储区{ld_note}，Top {len(top_symbols)} 大符号如下："
    )
    return ElfMemoryReport(
        elf_path=str(elf),
        arch=arch,
        text_bytes=text_b,
        data_bytes=data_b,
        bss_bytes=bss_b,
        regions=region_usages,
        top_symbols=top_symbols,
        summary=summary,
        ld_path=str(chosen_ld) if chosen_ld else "",
        is_h7_layout=is_h7,
    )
