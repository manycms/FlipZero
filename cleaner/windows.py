"""Optional per-user Windows startup and single-instance guard."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "FlipZero"
LEGACY_RUN_NAME = "TelegramCleaner"


def startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    python = Path(sys.executable).resolve()
    if python.name.lower() == "python.exe":
        python = python.with_name("pythonw.exe")
    main = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{python}" "{main}"'


def startup_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_PATH) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
            return value == startup_command()
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    if os.name != "nt":
        raise RuntimeError("Автозапуск поддерживается только на Windows")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_PATH, 0,
                            winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, startup_command())
            try:
                winreg.DeleteValue(key, LEGACY_RUN_NAME)
            except FileNotFoundError:
                pass
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


class SingleInstance:
    def __init__(self):
        self.handle = None
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            self.handle = kernel32.CreateMutexW(None, 0, "Local\\FlipZeroSingleInstance2026")
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            if ctypes.get_last_error() == 183:
                kernel32.CloseHandle(ctypes.c_void_p(self.handle))
                self.handle = None
                raise RuntimeError("FlipZero уже запущен")

    def close(self):
        if self.handle:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None
