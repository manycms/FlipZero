"""Encrypt the entire Telethon StringSession and API key using Windows DPAPI."""
from __future__ import annotations

import ctypes
import json
import os
import threading
from ctypes import wintypes
from pathlib import Path

from .config import atomic_write, data_dir


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(payload: bytes, encrypt: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI доступен только в Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(payload, len(payload))
    blob_in = _DATA_BLOB(len(payload), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    blob_out = _DATA_BLOB()
    if encrypt:
        success = crypt32.CryptProtectData(ctypes.byref(blob_in), "FlipZero",
            None, None, None, 0, ctypes.byref(blob_out))
    else:
        success = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None,
            None, None, None, 0, ctypes.byref(blob_out))
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


class SecretStore:
    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "auth.dpapi"
        self._write_lock = threading.RLock()

    def load(self) -> dict:
        if not self.path.exists():
            return {"api_id": "", "api_hash": "", "session": ""}
        data = json.loads(_dpapi(self.path.read_bytes(), False).decode("utf-8"))
        return {k: str(data.get(k, "")) for k in ("api_id", "api_hash", "session")}

    def save(self, data: dict) -> None:
        data = {k: str(data.get(k, "")) for k in ("api_id", "api_hash", "session")}
        packed = json.dumps(data, ensure_ascii=False).encode("utf-8")
        atomic_write(self.path, _dpapi(packed, True))

    def save_credentials(self, api_id: str, api_hash: str) -> None:
        # Tk and the Telegram worker share this store. Never let a credential
        # write restore a session that the worker has just invalidated.
        with self._write_lock:
            data = self.load()
            data.update(api_id=api_id, api_hash=api_hash)
            self.save(data)

    def save_session(self, session: str) -> None:
        with self._write_lock:
            data = self.load()
            data["session"] = session
            self.save(data)

    def clear_session(self) -> None:
        with self._write_lock:
            try:
                data = self.load()
            except (OSError, ValueError, TypeError, RuntimeError):
                # Explicit user-requested reset also repairs an unreadable DPAPI file.
                self.path.unlink(missing_ok=True)
                return
            data["session"] = ""
            self.save(data)
