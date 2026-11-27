"""Standalone FlipZeroUpdater.exe. Wait for FlipZero to exit, then replace binaries.

No network access. Receives only a SHA256-verified downloaded archive. The
portable installation directory must be writable by the current user.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

MAX_ARCHIVE_BYTES = 180 * 1024 * 1024
MAX_SINGLE_EXE_BYTES = 160 * 1024 * 1024
ALLOWED_MEMBERS = {"FlipZero.exe", "FlipZeroUpdater.exe"}


class InstallerError(Exception):
    pass


def inspect_archive(path: Path, expected_hash: str) -> dict[str, bytes]:
    if len(expected_hash) != 64 or any(c not in "0123456789abcdef" for c in expected_hash):
        raise InstallerError("Invalid digest")
    if not path.is_file() or path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise InstallerError("Invalid archive size")
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        while block := fp.read(256 * 1024):
            digest.update(block)
    if digest.hexdigest() != expected_hash:
        raise InstallerError("Archive checksum mismatch")
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            names = [info.filename for info in infos]
            if set(names) != ALLOWED_MEMBERS or len(names) != 2:
                raise InstallerError("Archive must contain exactly the two program executables")
            if any(i.is_dir() or i.file_size > MAX_SINGLE_EXE_BYTES or i.file_size <= 0 for i in infos):
                raise InstallerError("Invalid archive members")
            contents = {i.filename: z.read(i) for i in infos}
            if any(len(value) > MAX_SINGLE_EXE_BYTES for value in contents.values()):
                raise InstallerError("Oversized file in archive")
            if any(not value.startswith(b"MZ") for value in contents.values()):
                raise InstallerError("Invalid executable signature")
            return contents
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise InstallerError("Cannot open release archive") from exc


def wait_for_exit(pid: int, timeout: int = 75) -> bool:
    if pid < 1:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        h = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return True
        try:
            return kernel32.WaitForSingleObject(h, timeout * 1000) == 0
        finally:
            kernel32.CloseHandle(h)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(.2)
    return False


def _replace_with_retries(src: Path, dst: Path, *, attempts: int = 30) -> None:
    """One-file PyInstaller parent can briefly retain a Windows file lock."""
    last = None
    for index in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last = exc
            time.sleep(.5)
    if last is not None:
        raise last


def apply_release(package: Path, sha256: str, target: Path) -> None:
    """Validate, stage, backup and install. Roll back changed targets on failure."""
    target = Path(target).resolve()
    if target.name.lower() != "flipzero.exe":
        raise InstallerError("Unexpected installation target")
    directory = target.parent
    if not directory.is_dir() or not target.is_file():
        raise InstallerError("FlipZero installation not found")
    contents = inspect_archive(package, sha256)
    # Stage files in the same directory for reliable same-volume os.replace.
    stage_paths = {}
    changed = []
    backups = []
    try:
        for name, content in contents.items():
            fd, tmp = tempfile.mkstemp(prefix=".fz-update-", suffix=".exe", dir=str(directory))
            stage = Path(tmp)
            try:
                with os.fdopen(fd, "wb") as fp:
                    fp.write(content)
                    fp.flush()
                    os.fsync(fp.fileno())
            except Exception:
                stage.unlink(missing_ok=True)
                raise
            stage_paths[name] = stage
        for name in ("FlipZero.exe", "FlipZeroUpdater.exe"):
            dest = directory / name
            old = directory / (name + ".previous")
            if dest.is_file():
                shutil.copy2(dest, old)  # Keep previous working version for manual recovery.
                backups.append((dest, old))
            _replace_with_retries(stage_paths[name], dest)
            changed.append(dest)
    except Exception as exc:
        for dest, previous in reversed(backups):
            try:
                if previous.exists():
                    shutil.copy2(previous, dest)
            except OSError:
                pass
        raise InstallerError("Could not replace program files; previous version restored when possible") from exc
    finally:
        for tmp in stage_paths.values():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def log_error(message: str) -> None:
    base = Path(os.getenv("LOCALAPPDATA") or tempfile.gettempdir()) / "FlipZero"
    try:
        base.mkdir(parents=True, exist_ok=True)
        with (base / "update-install.log").open("a", encoding="utf-8") as fp:
            fp.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + message + "\n")
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--pid", required=True, type=int)
    args = parser.parse_args()
    try:
        if not wait_for_exit(args.pid):
            raise InstallerError("FlipZero did not exit before timeout")
        apply_release(args.archive, args.sha256, args.target)
        env = dict(os.environ)
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        subprocess.Popen([str(args.target)], cwd=str(args.target.parent), env=env, close_fds=True)
        try:
            args.archive.unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    except Exception as exc:
        log_error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
