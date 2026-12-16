"""当前用户 User PATH 的读写（只触碰 HKCU\\Environment 的 Path 一个值）。

为什么不用 ``[Environment]::SetEnvironmentVariable(..., 'User')``：
Windows PowerShell 5.1（.NET Framework）调用它时会把注册表值类型写成 ``REG_SZ``，
原本 ``REG_EXPAND_SZ`` 中的 ``%USERPROFILE%`` 等条目从此不再展开（winget、
WindowsApps 别名等随之失效）。这里直接用 winreg 读写并保留值类型，写完后广播
``WM_SETTINGCHANGE`` 通知资源管理器与新开的终端刷新环境变量。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore

REG_SZ = 1
REG_EXPAND_SZ = 2

_ENV_SUBKEY = "Environment"
_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002


class UserPathAccessError(OSError):
    """User PATH 读取或类型异常，必须中止写入以免覆盖原值。"""


def read_user_path() -> tuple[str, int]:
    """返回 (User PATH 原始未展开字符串, 注册表值类型)。

    只有「键或值不存在」才视为空 PATH；权限不足等其他错误直接抛出，
    调用方据此中止写入，绝不把读取失败当成空字符串再覆盖回去。
    """
    if winreg is None:
        return os.environ.get("PATH", ""), REG_EXPAND_SZ
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ENV_SUBKEY, 0, winreg.KEY_READ)
    except FileNotFoundError:
        return "", REG_EXPAND_SZ
    with key:
        try:
            value, value_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return "", REG_EXPAND_SZ
    if value_type not in (REG_SZ, REG_EXPAND_SZ):
        raise UserPathAccessError(f"User PATH 注册表值类型异常（{value_type}），已中止以免破坏原值")
    return str(value), int(value_type)


def choose_value_type(value: str, original_type: int) -> int:
    """含 % 变量时必须用 REG_EXPAND_SZ；否则保持原类型。"""
    if "%" in value:
        return REG_EXPAND_SZ
    return original_type if original_type in (REG_SZ, REG_EXPAND_SZ) else REG_EXPAND_SZ


def broadcast_environment_change() -> None:
    """广播环境变量变更，使新开的资源管理器子进程 / 终端读取到新 PATH。"""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        send = user32.SendMessageTimeoutW
        send.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPCWSTR,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send.restype = ctypes.c_size_t
        result = ctypes.c_size_t(0)
        send(_HWND_BROADCAST, _WM_SETTINGCHANGE, 0, "Environment", _SMTO_ABORTIFHUNG, 5000, ctypes.byref(result))
    except (AttributeError, OSError):
        pass


def write_user_path(value: str, value_type: int = REG_EXPAND_SZ) -> None:
    """写入当前用户 User PATH 并保留/修正值类型（绝不触碰 HKLM 与 Machine PATH）。"""
    if winreg is None:
        raise OSError("当前系统不支持写入 Windows User PATH")
    final_type = choose_value_type(value, value_type)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ENV_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, final_type, value)
    broadcast_environment_change()
