"""JSONC 容错解析，以及「保留注释与格式」的原位增量修改。

VS Code 的 settings.json / keybindings.json / tasks.json 都是 JSONC。旧版做法是
「解析 → 合并 → 整文件 json.dumps 写回」，会丢掉用户的全部注释与排版。
本模块改为只替换被修改键的值文本、把新增键插到对象末尾，其余字节原样保留；
修改结果会再解析一次与期望值逐项比对，不一致时才回退到整文件重写。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Any, Optional

from core.textio import read_text_keep_newline, write_text_atomic


# ----------------------------------------------------------------------
# 1. 容错解析
# ----------------------------------------------------------------------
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

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = i + 2 if i + 1 < n else n
            continue

        out.append(ch)
        i += 1

    no_comments = "".join(out)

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
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")


def has_jsonc_extras(text: str) -> bool:
    """判断文本是否含注释或尾随逗号（整文件重写会丢失这些内容）。"""
    body = text[1:] if text.startswith("\ufeff") else text
    return strip_jsonc(body) != body


# ----------------------------------------------------------------------
# 2. 结构扫描（只定位顶层成员的字节区间，不改动任何其他字符）
# ----------------------------------------------------------------------
class JsoncEditError(ValueError):
    """JSONC 结构无法安全原位修改。"""


@dataclass
class _Item:
    key: Optional[str]
    start: int
    value_start: int
    value_end: int


def _skip_trivia(text: str, i: int) -> int:
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n\ufeff":
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                j = text.find("\n", i)
                i = n if j == -1 else j + 1
                continue
            if nxt == "*":
                j = text.find("*/", i + 2)
                if j == -1:
                    raise JsoncEditError("存在未闭合的 /* 块注释")
                i = j + 2
                continue
        break
    return i


def _scan_string(text: str, i: int) -> int:
    n = len(text)
    j = i + 1
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            return j + 1
        if c == "\n":
            break
        j += 1
    raise JsoncEditError("存在未闭合的字符串")


def _scan_value(text: str, i: int) -> int:
    n = len(text)
    if i >= n:
        raise JsoncEditError("值缺失")
    c = text[i]
    if c == '"':
        return _scan_string(text, i)
    if c in "{[":
        depth = 0
        j = i
        while j < n:
            j = _skip_trivia(text, j)
            if j >= n:
                break
            c = text[j]
            if c == '"':
                j = _scan_string(text, j)
                continue
            if c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        raise JsoncEditError("括号不匹配")
    j = i
    while j < n and text[j] not in ",}] \t\r\n/":
        j += 1
    if j == i:
        raise JsoncEditError(f"位置 {i} 处无法识别的值")
    return j


def _append_point(text: str, items: list[_Item], close_idx: int) -> tuple[int, bool]:
    """返回 (新成员插入位置, 原末尾是否带尾随逗号)。

    有尾随逗号时插到逗号所在行末（跳过同一行的 // 注释），使原有行尾注释仍跟着原成员。
    """
    last = items[-1]
    j = _skip_trivia(text, last.value_end)
    if j < close_idx and text[j] == ",":
        k = j + 1
        line_end = text.find("\n", k)
        line_end = close_idx if line_end == -1 or line_end > close_idx else line_end
        seg = text[k:line_end]
        if seg.strip() == "" or seg.strip().startswith("//"):
            return line_end, True
        return k, True
    return last.value_end, False


def _scan_container(text: str, opener: str) -> tuple[int, int, list[_Item]]:
    closer = "}" if opener == "{" else "]"
    n = len(text)
    i = _skip_trivia(text, 0)
    if i >= n or text[i] != opener:
        raise JsoncEditError(f"根节点不是 {opener}")
    open_idx = i
    i += 1
    items: list[_Item] = []
    while True:
        i = _skip_trivia(text, i)
        if i >= n:
            raise JsoncEditError("根节点未闭合")
        if text[i] == closer:
            return open_idx, i, items
        start = i
        key: Optional[str] = None
        if opener == "{":
            if text[i] != '"':
                raise JsoncEditError("对象键必须是字符串")
            key_end = _scan_string(text, i)
            key = json.loads(text[i:key_end])
            i = _skip_trivia(text, key_end)
            if i >= n or text[i] != ":":
                raise JsoncEditError("键后缺少冒号")
            i = _skip_trivia(text, i + 1)
        value_end = _scan_value(text, i)
        items.append(_Item(key=key, start=start, value_start=i, value_end=value_end))
        i = _skip_trivia(text, value_end)
        if i < n and text[i] == ",":
            i += 1
            continue
        if i < n and text[i] == closer:
            return open_idx, i, items
        raise JsoncEditError("成员之间缺少逗号")


def _line_indent(text: str, pos: int) -> Optional[str]:
    line_start = text.rfind("\n", 0, pos) + 1
    seg = text[line_start:pos]
    return seg if seg.strip() == "" else None


def _detect_indent(text: str, open_idx: int, items: list[_Item], default_unit: str) -> tuple[str, str, str]:
    """返回 (根节点所在行缩进, 成员缩进, 单级缩进单位)。"""
    base = _line_indent(text, open_idx) or ""
    member = ""
    for it in items:
        ind = _line_indent(text, it.start)
        if ind:
            member = ind
            break
    if not member:
        member = base + default_unit
    unit = member[len(base):] if member.startswith(base) and len(member) > len(base) else default_unit
    return base, member, unit


def _format_value(value: Any, member_indent: str, unit: str) -> str:
    dumped = json.dumps(value, ensure_ascii=False, indent=unit)
    return dumped.replace("\n", "\n" + member_indent)


def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    for start, end, new in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + new + text[end:]
    return text


def patch_jsonc_object_text(text: str, updates: dict[str, Any], default_indent: int = 4) -> str:
    """原位修改 JSONC 对象：替换已有键的值、在末尾追加新键，其余字节不变。"""
    unit_default = " " * default_indent
    if not strip_jsonc(text).strip():
        body = json.dumps(updates, ensure_ascii=False, indent=default_indent)
        prefix = text.rstrip()
        return (prefix + "\n" if prefix else "") + body + "\n"

    open_idx, _close_idx, items = _scan_container(text, "{")
    base, member_indent, unit = _detect_indent(text, open_idx, items, unit_default)
    last_by_key = {it.key: it for it in items}

    edits: list[tuple[int, int, str]] = []
    for key, value in updates.items():
        it = last_by_key.get(key)
        if it is not None:
            edits.append((it.value_start, it.value_end, _format_value(value, member_indent, unit)))

    new_entries = [
        f"\n{member_indent}{json.dumps(k, ensure_ascii=False)}: {_format_value(v, member_indent, unit)}"
        for k, v in updates.items()
        if k not in last_by_key
    ]
    if new_entries:
        if items:
            pos, trailing = _append_point(text, items, _close_idx)
            if trailing:
                edits.append((pos, pos, "".join(e + "," for e in new_entries)))
            else:
                edits.append((pos, pos, "," + ",".join(new_entries)))
        else:
            edits.append((open_idx + 1, open_idx + 1, ",".join(new_entries) + "\n" + base))
    return _apply_edits(text, edits)


def _line_tail_end(text: str, pos: int) -> int:
    """pos 之后同一行只剩空白或 // 注释时，返回到行尾换行之后的位置；否则原样返回 pos。"""
    nl = text.find("\n", pos)
    seg = text[pos:] if nl == -1 else text[pos:nl]
    if seg.strip() == "" or seg.strip().startswith("//"):
        return len(text) if nl == -1 else nl + 1
    return pos


def _removal_spans(text: str, items: list[_Item], removals: list[int], close_idx: int) -> list[tuple[int, int]]:
    """把要删除的下标按连续段分组，每段删一个区间：元素、分隔逗号和同一行的行尾注释；其它元素的注释保留。"""
    runs: list[list[int]] = []
    for i in sorted(r for r in removals if 0 <= r < len(items)):
        if runs and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    spans: list[tuple[int, int]] = []
    for run in runs:
        first, last = items[run[0]], items[run[-1]]
        line_start = text.rfind("\n", 0, first.start) + 1
        own_line = text[line_start:first.start].strip() == ""
        j = _skip_trivia(text, last.value_end)
        if j < close_idx and text[j] == ",":  # 后面还有元素：删到分隔逗号（及其行尾注释）为止
            start = line_start if own_line else first.start
            spans.append((start, _line_tail_end(text, j + 1) if own_line else j + 1))
        elif run[0] > 0:  # 删到数组末尾：去掉前一个元素后面的逗号，保留那一行的行尾注释
            prev = items[run[0] - 1]
            k = _skip_trivia(text, prev.value_end)
            if text[k] != ",":
                raise JsoncEditError("找不到分隔逗号")
            spans.append((k, k + 1))
            start = line_start if own_line else first.start
            spans.append((start, _line_tail_end(text, last.value_end) if own_line else last.value_end))
        else:
            raise JsoncEditError("删除全部元素，改为整文件重写")
    return spans


def patch_jsonc_array_text(
    text: str,
    replacements: dict[int, Any],
    appends: list[Any],
    default_indent: int = 4,
    removals: Iterable[int] = (),
) -> str:
    """原位修改 JSONC 数组：按下标替换 / 删除元素、在末尾追加新元素。"""
    unit_default = " " * default_indent
    removals = sorted(set(removals))
    if not strip_jsonc(text).strip():
        body = json.dumps(list(appends), ensure_ascii=False, indent=default_indent)
        prefix = text.rstrip()
        return (prefix + "\n" if prefix else "") + body + "\n"

    open_idx, _close_idx, items = _scan_container(text, "[")
    base, member_indent, unit = _detect_indent(text, open_idx, items, unit_default)
    if removals:
        if appends or len(removals) >= len(items) or any(i in replacements for i in removals):
            raise JsoncEditError("删除与追加 / 替换同时发生，改为整文件重写")
        edits = [(s, e, "") for s, e in _removal_spans(text, items, removals, _close_idx)]
        spans = sorted((s, e) for s, e, _ in edits)
        if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
            raise JsoncEditError("删除区间重叠，改为整文件重写")
        for idx, value in replacements.items():
            if 0 <= idx < len(items):
                it = items[idx]
                edits.append((it.value_start, it.value_end, _format_value(value, member_indent, unit)))
        return _apply_edits(text, edits)
    edits: list[tuple[int, int, str]] = []
    for idx, value in replacements.items():
        if 0 <= idx < len(items):
            it = items[idx]
            edits.append((it.value_start, it.value_end, _format_value(value, member_indent, unit)))
    new_entries = [f"\n{member_indent}{_format_value(v, member_indent, unit)}" for v in appends]
    if new_entries:
        if items:
            pos, trailing = _append_point(text, items, _close_idx)
            if trailing:
                edits.append((pos, pos, "".join(e + "," for e in new_entries)))
            else:
                edits.append((pos, pos, "," + ",".join(new_entries)))
        else:
            edits.append((open_idx + 1, open_idx + 1, ",".join(new_entries) + "\n" + base))
    return _apply_edits(text, edits)


# ----------------------------------------------------------------------
# 3. 带校验的合并（原位修改失败或校验不一致时回退整文件重写）
# ----------------------------------------------------------------------
@dataclass
class JsoncMergeResult:
    text: str
    preserved_format: bool
    had_comments: bool


def merge_jsonc_object_text(original: str, updates: dict[str, Any]) -> JsoncMergeResult:
    existing = parse_jsonc(original, default={}) if original.strip() else {}
    if not isinstance(existing, dict):
        raise ValueError("JSON 根节点不是对象")
    expected = dict(existing)
    expected.update(updates)
    had_comments = has_jsonc_extras(original)
    try:
        new_text = patch_jsonc_object_text(original, updates)
        if parse_jsonc(new_text, default={}) == expected:
            return JsoncMergeResult(new_text, True, had_comments)
    except (JsoncEditError, ValueError):
        pass
    return JsoncMergeResult(json.dumps(expected, ensure_ascii=False, indent=4) + "\n", False, had_comments)


def merge_jsonc_array_text(
    original: str, replacements: dict[int, Any], appends: list[Any], removals: Iterable[int] = ()
) -> JsoncMergeResult:
    existing = parse_jsonc(original, default=[]) if original.strip() else []
    if not isinstance(existing, list):
        raise ValueError("JSON 根节点不是数组")
    removals = set(removals)
    expected = list(existing)
    for idx, value in replacements.items():
        if 0 <= idx < len(expected):
            expected[idx] = value
    expected = [v for i, v in enumerate(expected) if i not in removals]
    expected.extend(appends)
    had_comments = has_jsonc_extras(original)
    try:
        if removals and appends:
            # 先原位删除，再在结果上原位追加，两步都能保留注释
            step = patch_jsonc_array_text(original, replacements, [], removals=removals)
            new_text = patch_jsonc_array_text(step, {}, appends)
        else:
            new_text = patch_jsonc_array_text(original, replacements, appends, removals=removals)
        if parse_jsonc(new_text, default=[]) == expected:
            return JsoncMergeResult(new_text, True, had_comments)
    except (JsoncEditError, ValueError):
        pass
    return JsoncMergeResult(json.dumps(expected, ensure_ascii=False, indent=4) + "\n", False, had_comments)


def _read_original(path: Path) -> tuple[str, str]:
    if not path.is_file():
        return "", "\n"
    text, newline = read_text_keep_newline(path)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text, newline


def merge_jsonc_object_file(path: Path | str, updates: dict[str, Any]) -> JsoncMergeResult:
    """把 updates 合并写入 JSONC 对象文件，尽可能保留注释与排版。"""
    p = Path(path)
    original, newline = _read_original(p)
    result = merge_jsonc_object_text(original, updates)
    write_text_atomic(p, result.text, newline=newline)
    return result


def merge_jsonc_array_file(
    path: Path | str, replacements: dict[int, Any], appends: list[Any], removals: Iterable[int] = ()
) -> JsoncMergeResult:
    """把替换、删除与追加写入 JSONC 数组文件，尽可能保留注释与排版。"""
    p = Path(path)
    original, newline = _read_original(p)
    result = merge_jsonc_array_text(original, replacements, appends, removals)
    write_text_atomic(p, result.text, newline=newline)
    return result


def preview_object_merge(path: Path | str, updates: dict[str, Any]) -> JsoncMergeResult:
    """只读预演合并结果（不写盘），供界面提示是否能保留注释。"""
    original, _ = _read_original(Path(path))
    return merge_jsonc_object_text(original, updates)
