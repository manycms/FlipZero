"""Windows Authenticode integration for FlipZero releases.

Requires a genuine public-trust code-signing identity. The unrelated Ed25519
update-manifest key must never be used for Authenticode or uploaded publicly.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

EXE_NAMES = ("FlipZero.exe", "FlipZeroUpdater.exe")
TIMESTAMP_URL = "http://timestamp.digicert.com"


class SigningError(RuntimeError):
    pass


def signing_mode(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    modes = {
        "store": bool(env.get("FLIPZERO_SIGN_CERT_SHA1", "").strip()),
        "artifact": bool(env.get("FLIPZERO_ARTIFACT_SIGN_DLIB", "").strip() or
                         env.get("FLIPZERO_ARTIFACT_SIGN_METADATA", "").strip()),
    }
    if all(modes.values()):
        raise SigningError("Set either a certificate-store thumbprint or Artifact Signing, not both.")
    return next((name for name, active in modes.items() if active), "unsigned")


def find_signtool(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    explicit = env.get("FLIPZERO_SIGNTOOL", "").strip().strip('"')
    if explicit:
        found = Path(explicit)
        if not found.is_file():
            raise SigningError("FLIPZERO_SIGNTOOL does not point to an existing file.")
        return found
    found = shutil.which("signtool.exe")
    if found:
        return Path(found)
    program_files = env.get("ProgramFiles(x86)") or env.get("ProgramFiles")
    if program_files:
        base = Path(program_files) / "Windows Kits" / "10" / "bin"
        if base.is_dir():
            candidates = sorted(base.glob("*/x64/signtool.exe"), reverse=True)
            if candidates:
                return candidates[0]
    raise SigningError("SignTool.exe not found. Install Windows SDK or set FLIPZERO_SIGNTOOL.")


def signing_command(exe: Path, *, env: dict[str, str] | None = None,
                    signtool: Path | None = None) -> list[str] | None:
    env = os.environ if env is None else env
    mode = signing_mode(env)
    if mode == "unsigned":
        return None
    tool = signtool or find_signtool(env)
    cmd = [str(tool), "sign", "/fd", "SHA256", "/tr",
           env.get("FLIPZERO_SIGN_TIMESTAMP", TIMESTAMP_URL), "/td", "SHA256",
           "/d", "FlipZero"]
    if mode == "store":
        thumbprint = re.sub(r"\s+", "", env["FLIPZERO_SIGN_CERT_SHA1"]).upper()
        if not re.fullmatch(r"[A-F0-9]{40}", thumbprint):
            raise SigningError("FLIPZERO_SIGN_CERT_SHA1 must contain 40 hex characters.")
        cmd.extend(["/s", "My", "/sha1", thumbprint])
        if env.get("FLIPZERO_SIGN_MACHINE_STORE") == "1":
            cmd.append("/sm")
    else:
        dlib = Path(env.get("FLIPZERO_ARTIFACT_SIGN_DLIB", ""))
        metadata = Path(env.get("FLIPZERO_ARTIFACT_SIGN_METADATA", ""))
        if not dlib.is_file() or not metadata.is_file():
            raise SigningError("Set paths to an existing Artifact Signing DLIB and metadata JSON.")
        cmd.extend(["/dlib", str(dlib), "/dmdf", str(metadata)])
    cmd.append(str(exe))
    return cmd


def authenticode_status(exe: Path, *, runner=subprocess.run,
                        platform: str | None = None) -> dict[str, str]:
    """Return real Windows Authenticode chain status, not the update-manifest status."""
    platform = os.name if platform is None else platform
    if platform != "nt":
        raise SigningError("Authenticode verification requires Windows PowerShell on Windows.")
    ps_script = (
        "$ErrorActionPreference='Stop';"
        "$s=Get-AuthenticodeSignature -LiteralPath $env:FLIPZERO_VERIFY_TARGET;"
        "[pscustomobject]@{status=[string]$s.Status;"
        "subject=$(if($s.SignerCertificate){$s.SignerCertificate.Subject}else{''});"
        "thumbprint=$(if($s.SignerCertificate){$s.SignerCertificate.Thumbprint}else{''})}"
        " | ConvertTo-Json -Compress"
    )
    env = dict(os.environ, FLIPZERO_VERIFY_TARGET=str(exe.resolve()))
    try:
        result = runner(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env=env, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SigningError("Could not inspect Authenticode signature: " + str(exc)) from exc
    if result.returncode != 0:
        raise SigningError("Windows could not verify Authenticode: " + result.stderr[-600:])
    try:
        data = json.loads(result.stdout.strip())
    except (TypeError, ValueError) as exc:
        raise SigningError("Invalid PowerShell signature verification result") from exc
    return {"status": str(data.get("status", "")),
            "subject": str(data.get("subject") or ""),
            "thumbprint": str(data.get("thumbprint") or "")}


def verify_release_signatures(dist: Path, *, inspector=authenticode_status) -> dict[str, dict[str, str]]:
    statuses = {}
    for name in EXE_NAMES:
        exe = dist / name
        if not exe.is_file():
            raise SigningError("Missing release executable: " + name)
        status = inspector(exe)
        if status.get("status") != "Valid" or not status.get("thumbprint"):
            raise SigningError(f"{name} does not have a trusted, valid Authenticode signature "
                               f"(Windows status: {status.get('status')!r}).")
        statuses[name] = status
    subjects = {info["subject"] for info in statuses.values()}
    thumbprints = {info["thumbprint"].upper() for info in statuses.values()}
    if len(subjects) != 1 or len(thumbprints) != 1:
        raise SigningError("The two EXEs are not signed by the same publisher identity.")
    return statuses


def sign_release_exes(dist: Path, *, env: dict[str, str] | None = None,
                     runner=subprocess.run, inspector=authenticode_status) -> dict[str, dict[str, str]] | None:
    env = os.environ if env is None else env
    mode = signing_mode(env)
    if mode == "unsigned":
        return None
    signtool = find_signtool(env)
    for name in EXE_NAMES:
        exe = dist / name
        cmd = signing_command(exe, env=env, signtool=signtool)
        assert cmd is not None
        try:
            result = runner(cmd, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SigningError("SignTool failed to start: " + str(exc)) from exc
        if result.returncode != 0:
            raise SigningError(f"Code signing failed for {name}: {(result.stderr + result.stdout)[-1100:]}")
    return verify_release_signatures(dist, inspector=inspector)
