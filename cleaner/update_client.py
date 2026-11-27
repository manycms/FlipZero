"""Signed HTTPS update protocol for FlipZero. No Telegram data is transmitted.

The Ed25519 signing key is NEVER included in this app. It belongs to the release
publisher and is kept offline. This module embeds its public verification key.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MANIFEST_URL = "https://manycms.ru/flipzero/update/latest.json"
PUBLIC_KEY_B64 = "+ZlxrTPDZY1pSEpP7203Ge+bB6eL7JhSw4Cb+HJRluw="
MAX_MANIFEST_BYTES = 16384
MAX_PACKAGE_BYTES = 180 * 1024 * 1024
VERSION_RE = re.compile(r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    """An update could not be checked, downloaded, or safely installed."""


def version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not VERSION_RE.fullmatch(value):
        raise UpdateError("Некорректный номер версии.")
    return tuple(int(v) for v in value.split("."))


def _fetch(url: str, max_bytes: int, timeout: int = 10) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "FlipZero-Updater/1.6", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.geturl() != url:  # do not follow redirects to untrusted hosts
                raise UpdateError("Неожиданное перенаправление сервера обновлений.")
            data = response.read(max_bytes + 1)
    except (OSError, urllib.error.URLError) as exc:
        raise UpdateError("Сервер обновлений сейчас недоступен.") from exc
    if len(data) > max_bytes:
        raise UpdateError("Слишком большой ответ сервера обновлений.")
    return data


def _validate_url(url: str) -> None:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise UpdateError("Некорректная ссылка на обновление.") from exc
    if (parsed.scheme != "https" or parsed.netloc != "manycms.ru" or
        not (parsed.path.startswith("/flipzero/releases/") or parsed.path == "/flipzero/FlipZero_Windows.zip") or
        not parsed.path.endswith(".zip") or parsed.username or parsed.password or
        parsed.query or parsed.fragment or ".." in parsed.path):
        raise UpdateError("Недопустимый адрес архива обновления.")


def validate_manifest(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("platform") != "win-x64":
        raise UpdateError("Неподдерживаемый формат обновления.")
    version_tuple(data.get("version", ""))
    _validate_url(data.get("url", ""))
    if not SHA256_RE.fullmatch(str(data.get("sha256", ""))):
        raise UpdateError("Не указан корректный контрольный хеш.")
    size = data.get("size")
    if type(size) is not int or not 0 < size <= MAX_PACKAGE_BYTES:
        raise UpdateError("Недопустимый размер архива обновления.")
    notes = data.get("notes", [])
    if not isinstance(notes, list) or len(notes) > 8 or any(not isinstance(x, str) or len(x) > 180 for x in notes):
        raise UpdateError("Некорректный список изменений.")
    return data


def canonical_manifest(data: dict) -> bytes:
    """Canonical bytes signed by publisher; signature field is excluded."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_signed_manifest(raw: bytes, public_key_b64: str = PUBLIC_KEY_B64) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("not an object")
        obj = dict(obj)
        signature = obj.pop("signature")
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64, validate=True))
        pub.verify(base64.b64decode(signature, validate=True), canonical_manifest(obj))
    except (InvalidSignature, ValueError, TypeError, KeyError) as exc:
        raise UpdateError("Подлинность данных об обновлении не подтверждена.") from exc
    return validate_manifest(obj)


def check_for_update(current_version: str, *, fetch: Callable[[str, int], bytes] = _fetch) -> dict | None:
    raw = fetch(MANIFEST_URL, MAX_MANIFEST_BYTES)
    manifest = verify_signed_manifest(raw)
    if version_tuple(manifest["version"]) <= version_tuple(current_version):
        return None
    return manifest


def download_package(manifest: dict, folder: Path, progress: Callable[[int, int], None] | None = None) -> Path:
    validate_manifest(manifest)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("FlipZero-" + manifest["version"] + ".zip")
    tmp = folder / (target.name + ".part")
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(manifest["url"], headers={"User-Agent": "FlipZero-Updater/1.6"})
    try:
        with urllib.request.urlopen(request, timeout=35) as response, tmp.open("wb") as output:
            if response.geturl() != manifest["url"]:
                raise UpdateError("Неожиданное перенаправление архива обновления.")
            while True:
                block = response.read(128 * 1024)
                if not block:
                    break
                total += len(block)
                if total > MAX_PACKAGE_BYTES or total > manifest["size"]:
                    raise UpdateError("Размер скачанного архива не совпадает с заявленным.")
                output.write(block)
                digest.update(block)
                if progress:
                    progress(total, manifest["size"])
        if total != manifest["size"] or digest.hexdigest() != manifest["sha256"]:
            raise UpdateError("Проверка целостности обновления не пройдена.")
        os.replace(tmp, target)
        return target
    except (OSError, urllib.error.URLError) as exc:
        raise UpdateError("Не удалось скачать обновление.") from exc
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def can_install(current_executable: str | None = None) -> bool:
    path = Path(current_executable or sys.executable)
    return (bool(getattr(sys, "frozen", False)) and os.name == "nt" and
            path.name.lower() == "flipzero.exe" and (path.parent / "FlipZeroUpdater.exe").is_file())


def start_install(package: Path, digest: str, *, pid: int | None = None, executable: Path | None = None) -> None:
    """Run a TEMP copy of the helper so the installed helper may also be replaced."""
    if not can_install():
        raise UpdateError("Автоустановка доступна в готовой Windows-сборке с обновляющим компонентом.")
    target = (executable or Path(sys.executable)).resolve()
    helper = target.with_name("FlipZeroUpdater.exe")
    tempdir = Path(tempfile.mkdtemp(prefix="FlipZero-install-"))
    helper_copy = tempdir / "FlipZeroUpdater.exe"
    try:
        shutil.copy2(helper, helper_copy)
        subprocess.Popen(
            [str(helper_copy), "--archive", str(Path(package).resolve()), "--sha256", digest,
             "--target", str(target), "--pid", str(pid or os.getpid())],
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            close_fds=True,
            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
            cwd=str(target.parent),
        )
    except OSError as exc:
        raise UpdateError("Не удалось запустить установку обновления.") from exc
