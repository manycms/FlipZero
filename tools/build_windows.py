"""Reliable Windows-only builder for FlipZero and FlipZeroUpdater.

Used by build-exe.bat and install.bat. Displays live output, writes a diagnostic
build-exe.log next to the batch file, and reports errors before the console closes.
No private signing key is needed for building local executables.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import os
import shutil
import subprocess
import sys
import traceback
import re
import venv
from datetime import datetime
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.windows_signing import SigningError, sign_release_exes, signing_mode

LOG = ROOT / "build-exe.log"
SUPPORTED = ((3, 11), (3, 12), (3, 13), (3, 14))
REQUIRED = (
    "main.py", "updater_helper.py", "requirements-build.txt",
    "requirements.txt", "assets/FlipZero.ico",
)


class BuildError(Exception):
    pass


def check_python(version: tuple[int, int] | None = None, *, windows: bool | None = None,
                 bits: int | None = None) -> None:
    version = version if version is not None else sys.version_info[:2]
    windows = (sys.platform == "win32") if windows is None else windows
    bits = (64 if sys.maxsize > 2**32 else 32) if bits is None else bits
    if not windows:
        raise BuildError("Build Windows EXEs on Windows 10/11, not Linux or macOS.")
    if version not in SUPPORTED or bits != 64:
        raise BuildError(
            "Use 64-bit Python 3.11, 3.12, 3.13 or 3.14. "
            "If the existing .venv is incompatible, remove only the .venv "
            "folder and rerun build-exe.bat with your installed Python."
        )


def check_sources(root: Path) -> None:
    missing = [p for p in REQUIRED if not (root / p).is_file()]
    if missing:
        raise BuildError("Missing source files: " + ", ".join(missing) +
                         ". Unzip the complete FlipZero source archive first.")



def write_version_resources(root: Path) -> tuple[Path, Path]:
    """Write descriptive PE version info without pretending to be a verified publisher."""
    version = runpy.run_path(str(root / "cleaner" / "version.py"))["APP_VERSION"]
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", version):
        raise BuildError("Invalid application version")
    numeric = tuple(map(int, version.split("."))) + (0,)
    numeric_str = ",".join(map(str, numeric))
    folder = root / "build" / "version-info"
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for exe_name, description in (("FlipZero", "FlipZero Telegram Utility"),
                                  ("FlipZeroUpdater", "FlipZero Update Installer")):
        path = folder / (exe_name + ".txt")
        # ProductName is a product name, not a claim about verified publisher identity.
        path.write_text(
            "VSVersionInfo(\n"
            f" ffi=FixedFileInfo(filevers=({numeric_str}),prodvers=({numeric_str}),"
            "mask=0x3f,flags=0x0,OS=0x40004,fileType=0x1,subtype=0x0,date=(0,0)),\n"
            " kids=[StringFileInfo([StringTable('040904b0',["
            f"StringStruct('FileDescription',{description!r}),"
            f"StringStruct('FileVersion',{version!r}),"
            f"StringStruct('InternalName',{exe_name!r}),"
            f"StringStruct('OriginalFilename',{(exe_name + '.exe')!r}),"
            "StringStruct('ProductName','FlipZero'),"
            f"StringStruct('ProductVersion',{version!r})"
            "]) ]),VarFileInfo([VarStruct('Translation',[1033,1200])])])\n",
            encoding="utf-8",
        )
        paths.append(path)
    return paths[0], paths[1]

def build_commands(python: Path, root: Path, *, dist_dir: Path | None = None) -> list[tuple[str, list[str]]]:
    py = str(python)
    output = ["--distpath", str(dist_dir)] if dist_dir is not None else []
    return [
        ("Install build dependencies", [py, "-m", "tools.offline_build_dependencies"]),
        ("Verify dependency consistency", [py, "-m", "pip", "check"]),
        ("Build FlipZero.exe", [
            py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
            "--collect-submodules", "pystray", "--collect-submodules", "python_socks", "--name", "FlipZero",
            "--icon", str(root / "assets" / "FlipZero.ico"),
            "--version-file", str(root / "build" / "version-info" / "FlipZero.txt"),
            "--add-data", "assets;assets", *output, "main.py",
        ]),
        ("Build FlipZeroUpdater.exe", [
            py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
            "--name", "FlipZeroUpdater",
            "--version-file", str(root / "build" / "version-info" / "FlipZeroUpdater.txt"),
            *output, "updater_helper.py",
        ]),
    ]


def emit(log: TextIO, message: str) -> None:
    print(message, flush=True)
    log.write(message + "\n")
    log.flush()


def run_step(title: str, cmd: list[str], *, log: TextIO, env: dict[str, str]) -> None:
    emit(log, "\n== " + title + " ==")
    emit(log, "Command: " + subprocess.list2cmdline(cmd))
    try:
        with subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                              errors="replace", bufsize=1) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                emit(log, line.rstrip("\r\n"))
            returncode = proc.wait()
    except OSError as exc:
        raise BuildError(f"Could not start {title}: {exc}") from exc
    if returncode != 0:
        raise BuildError(f"{title} failed with exit code {returncode}. See {LOG.name} above.")


def venv_python(root: Path) -> Path:
    return root / ".venv" / "Scripts" / "python.exe"


def verify_exes(root: Path, *, dist_dir: Path | None = None) -> None:
    folder = dist_dir if dist_dir is not None else root / "dist"
    for name in ("FlipZero.exe", "FlipZeroUpdater.exe"):
        path = folder / name
        if not path.is_file() or path.stat().st_size < 1024 * 1024:
            raise BuildError(f"Expected EXE is missing or unexpectedly small: {path}")
        with path.open("rb") as stream:
            if stream.read(2) != b"MZ":
                raise BuildError(f"Invalid EXE header: {path}")


def record_build(root: Path, *, dist_dir: Path | None = None) -> Path:
    """Bind the release version to the exact two EXEs that were just compiled."""
    folder = dist_dir if dist_dir is not None else root / "dist"
    version = runpy.run_path(str(root / "cleaner" / "version.py"))["APP_VERSION"]
    hashes = {}
    for name in ("FlipZero.exe", "FlipZeroUpdater.exe"):
        digest = hashlib.sha256()
        with (folder / name).open("rb") as exe:
            for chunk in iter(lambda: exe.read(1024 * 1024), b""):
                digest.update(chunk)
        hashes[name] = digest.hexdigest()
    receipt = folder / "build-receipt.json"
    receipt.write_text(json.dumps({"version": version, "sha256": hashes}, indent=2), encoding="utf-8")
    return receipt


def synchronize_dist(root: Path, staged: Path) -> tuple[bool, str]:
    """Best-effort legacy dist copies, without blocking the verified staged release.

    The release pipeline always consumes signed and hashed staged EXEs, so a
    running old FlipZero.exe cannot prevent a new release from being created.
    On partial synchronization, the legacy dist receipt is invalidated.
    """
    target = root / "dist"
    names = ("FlipZero.exe", "FlipZeroUpdater.exe")
    try:
        target.mkdir(parents=True, exist_ok=True)
        # Prepare *both* copies before touching either existing binary.
        for name in names:
            shutil.copy2(staged / name, target / (name + ".new"))
        (target / "build-receipt.json").unlink(missing_ok=True)
        for name in names:
            os.replace(target / (name + ".new"), target / name)
        receipt_tmp = target / "build-receipt.json.new"
        shutil.copy2(staged / "build-receipt.json", receipt_tmp)
        os.replace(receipt_tmp, target / "build-receipt.json")
        return True, "dist synchronized"
    except OSError as exc:
        # No stale receipt can mark a partially copied / old dist as fresh.
        try:
            (target / "build-receipt.json").unlink(missing_ok=True)
        except OSError:
            pass
        return False, (f"Windows could not replace an old EXE in dist: {exc}. "
                       "The verified staged EXEs will still be packaged for release.")
    finally:
        for name in (*names, "build-receipt.json"):
            try:
                (target / (name + ".new")).unlink(missing_ok=True)
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build FlipZero for Windows")
    parser.add_argument("--install-only", action="store_true", help="only prepare the Python environment")
    args = parser.parse_args(argv)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("w", encoding="utf-8", buffering=1) as log:
            try:
                emit(log, "FlipZero Windows build: " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                emit(log, f"Source: {ROOT}")
                emit(log, f"Python: {sys.executable} ({sys.version.split()[0]})")
                check_python()
                emit(log, "Python architecture: 64-bit; supported version")
                check_sources(ROOT)
                python = venv_python(ROOT)
                if not python.is_file():
                    emit(log, "Creating .venv with Python " + sys.version.split()[0])
                    try:
                        venv.EnvBuilder(with_pip=True, clear=False).create(str(ROOT / ".venv"))
                    except Exception as exc:
                        raise BuildError(f"Could not create .venv: {exc}") from exc
                if not python.is_file():
                    raise BuildError(f"Virtual environment Python missing: {python}")
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
                write_version_resources(ROOT)
                steps = build_commands(python, ROOT)
                run_step(*steps[0], log=log, env=env)
                run_step(*steps[1], log=log, env=env)
                if args.install_only:
                    emit(log, "\nSUCCESS: build requirements installed. Use build-exe.bat to build binaries.")
                    return 0
                # Build away from dist: a running installed copy of FlipZero.exe
                # must not block creating and publishing a new release.
                staged = ROOT / "build" / "release-stage"
                staged.mkdir(parents=True, exist_ok=True)
                (staged / "build-receipt.json").unlink(missing_ok=True)
                for title, cmd in build_commands(python, ROOT, dist_dir=staged)[2:]:
                    run_step(title, cmd, log=log, env=env)
                verify_exes(ROOT, dist_dir=staged)
                try:
                    mode = signing_mode()
                    if mode == "unsigned":
                        emit(log, "WARNING: Both EXEs are UNSIGNED. Chrome/SmartScreen may warn users. "
                                  "FTP release requires explicit unsigned-release confirmation.")
                    else:
                        emit(log, "Signing both EXEs with Windows Authenticode (" + mode + ")...")
                        signed = sign_release_exes(staged)
                        emit(log, "Authenticode: Valid; publisher: " +
                             signed["FlipZero.exe"]["subject"])
                except SigningError as exc:
                    raise BuildError("Authenticode code signing failed: " + str(exc)) from exc
                record_build(ROOT, dist_dir=staged)
                synced, message = synchronize_dist(ROOT, staged)
                if synced:
                    emit(log, "SUCCESS: dist/ was also synchronized with the new build.")
                else:
                    emit(log, "WARNING: " + message)
                    emit(log, "Close FlipZero from the tray before trying to replace old dist EXEs manually.")
                emit(log, "Verified release files: " + str(staged))
                emit(log, "\nSUCCESS: verified FlipZero.exe and FlipZeroUpdater.exe" +
                     (" (UNSIGNED TEST BUILD)" if mode == "unsigned" else " (SIGNED)"))
                return 0
            except BuildError as exc:
                emit(log, "\nBUILD FAILED: " + str(exc))
                return 1
            except Exception as exc:
                emit(log, "\nUNEXPECTED ERROR: " + str(exc))
                emit(log, traceback.format_exc())
                return 1
    except OSError as exc:
        print("Cannot write build-exe.log (check folder write permissions): " + str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
