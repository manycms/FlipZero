"""Offline-first dependency installation for the existing Windows builder.

The local wheel contains unmodified upstream python-socks 2.7.3 asyncio v1
modules. No download is needed for Smart Connect's added dependency. Other
missing dependencies may still require the original, TLS-verified pip index.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEEL_NAME = 'python_socks-2.7.3+flipzero.1-py3-none-any.whl'
WHEEL_SHA256 = '6a9c209bfddcc2c4c67f93259b940aa1521ddd0a9dfabca0444700115edd2e5c'
SOCKS_REQUIREMENT = 'python-socks[asyncio]>=2.7,<3'


def verify_wheel(root: Path) -> Path:
    wheel = root / 'vendor' / 'flipzero_socks' / WHEEL_NAME
    if not wheel.is_file():
        raise RuntimeError('Bundled python-socks wheel missing. Extract the complete dependency repair archive.')
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != WHEEL_SHA256:
        raise RuntimeError('Bundled python-socks wheel failed SHA-256 verification. Re-extract the original archive.')
    return wheel


def offline_env() -> dict[str, str]:
    # Ignore ambient pip index/find-links configuration for the offline stages.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('PIP_')}
    env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX='1', PIP_DISABLE_PIP_VERSION_CHECK='1')
    return env


def install_dependencies(root: Path = ROOT, *, runner=None) -> int:
    runner = subprocess.run if runner is None else runner
    root = root.resolve()
    wheel = verify_wheel(root)
    requirements = root / 'requirements-build.txt'
    if not requirements.is_file():
        raise RuntimeError('Missing requirements-build.txt')
    base = [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check']
    env = offline_env()

    def run(command, environment):
        print('Command: ' + subprocess.list2cmdline(command), flush=True)
        return runner(command, cwd=str(root), env=environment, check=False).returncode

    # The temporary directory contains exactly one verified candidate. Preserve
    # an already installed compatible upstream distribution instead of replacing it.
    print('OFFLINE: SHA-256 verified bundled python-socks; no package-index request.', flush=True)
    with tempfile.TemporaryDirectory(prefix='flipzero-socks-') as tmp:
        shutil.copyfile(wheel, Path(tmp) / wheel.name)
        rc = run(base + ['--no-index', '--find-links', tmp, SOCKS_REQUIREMENT], env)
        if rc:
            print('ERROR: local python-socks installation failed; refusing an unverified replacement.', flush=True)
            return rc

    # A fresh interpreter checks the actual installed asyncio API, not a mock.
    rc = run([sys.executable, '-c',
              'from python_socks import ProxyType; '
              'from python_socks.async_.asyncio import Proxy; '
              'assert ProxyType.SOCKS5 and callable(Proxy.connect); '
              'print("SOCKS5 asyncio import OK")'], env)
    if rc:
        return rc

    print('OFFLINE: checking all build requirements without accessing PyPI.', flush=True)
    rc = run(base + ['--no-index', '-r', str(requirements)], env)
    if not rc:
        print('SUCCESS: all build dependencies ready; no PyPI access needed.', flush=True)
        return 0

    print('Some OTHER build dependencies are missing or incompatible. '
          'Retrying the normal pip installation with TLS verification enabled.', flush=True)
    # Restore the user's usual pip config/CA settings. Do not introduce insecure
    # flags, HTTP mirrors or --trusted-host. SOCKS5 is already installed locally.
    return run(base + ['-r', str(requirements)], dict(os.environ))


def main() -> int:
    try:
        return install_dependencies()
    except (OSError, RuntimeError) as exc:
        print(f'DEPENDENCY SETUP FAILED: {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
