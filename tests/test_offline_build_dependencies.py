from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Support the tools directory both in the normal repo and in test import mode.
sys.path.insert(0, str(ROOT / 'tools'))
from offline_build_dependencies import (install_dependencies, verify_wheel,
                                        WHEEL_NAME, offline_env)
from tools.build_windows import build_commands


def test_bundled_wheel_and_installed_builder():
    assert verify_wheel(ROOT).name == WHEEL_NAME
    steps = build_commands(Path(sys.executable), ROOT, dist_dir=ROOT / 'build' / 'release-stage')
    assert steps[0][1][1:] == ['-m', 'tools.offline_build_dependencies']
    assert '--distpath' in steps[2][1]
    assert 'python_socks' in steps[2][1]


def test_no_network_when_dependencies_ready(monkeypatch):
    monkeypatch.setenv('PIP_FIND_LINKS', 'https://example.invalid/unwanted')
    calls = []
    def run(args, **kw):
        calls.append((args, kw))
        return SimpleNamespace(returncode=0)
    assert install_dependencies(ROOT, runner=run) == 0
    assert len(calls) == 3
    assert '--no-index' in calls[0][0] and '--no-index' in calls[2][0]
    assert calls[0][1]['env']['PIP_CONFIG_FILE'] == os.devnull
    assert 'PIP_FIND_LINKS' not in calls[0][1]['env']
    assert all('--trusted-host' not in args for args, _ in calls)


def test_other_missing_dependencies_allow_original_secure_install():
    calls = []
    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=1 if len(calls) == 3 else 0)
    assert install_dependencies(ROOT, runner=run) == 0
    assert len(calls) == 4
    assert '--no-index' not in calls[-1]
    assert '--trusted-host' not in calls[-1]


def test_failed_local_install_does_not_try_online():
    calls = []
    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=1)
    assert install_dependencies(ROOT, runner=run) == 1
    assert len(calls) == 1
    assert '--no-index' in calls[0]


def test_tampered_wheel_rejected_before_pip(tmp_path):
    folder = tmp_path / 'vendor' / 'flipzero_socks'
    folder.mkdir(parents=True)
    (folder / WHEEL_NAME).write_bytes(b'wrong wheel')
    with pytest.raises(RuntimeError, match='SHA-256'):
        install_dependencies(tmp_path, runner=lambda *a, **k: pytest.fail('must not launch pip'))


@pytest.mark.parametrize('auth', [False, True])
def test_real_asyncio_socks5_exchange(auth):
    # Real wire protocol with the bundled dependency; only loopback, no Telegram credentials.
    from python_socks import ProxyType
    from python_socks.async_.asyncio import Proxy

    async def scenario():
        finished = asyncio.get_running_loop().create_future()

        async def handler(reader, writer):
            try:
                ver, n = await reader.readexactly(2)
                methods = await reader.readexactly(n)
                assert ver == 5
                method = 2 if auth else 0
                assert method in methods
                writer.write(bytes([5, method]))
                await writer.drain()
                if auth:
                    ver, n = await reader.readexactly(2)
                    username = await reader.readexactly(n)
                    n = (await reader.readexactly(1))[0]
                    password = await reader.readexactly(n)
                    assert (ver, username, password) == (1, b'local-user', b'local-pass')
                    writer.write(b'\x01\x00')
                    await writer.drain()
                # Target is an IP; never resolve or open a real external destination.
                assert await reader.readexactly(4) == b'\x05\x01\x00\x01'
                assert await reader.readexactly(6) == bytes([192, 0, 2, 1, 1, 187])
                writer.write(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
                await writer.drain()
                assert await reader.readexactly(4) == b'test'
                writer.write(b'pass')
                await writer.drain()
                if not finished.done():
                    finished.set_result(True)
            except BaseException as exc:
                if not finished.done():
                    finished.set_exception(exc)
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handler, '127.0.0.1', 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            proxy = Proxy.create(proxy_type=ProxyType.SOCKS5, host='127.0.0.1', port=port,
                                 username='local-user' if auth else None,
                                 password='local-pass' if auth else None, rdns=True)
            sock = await proxy.connect(dest_host='192.0.2.1', dest_port=443, timeout=3)
            try:
                loop = asyncio.get_running_loop()
                await loop.sock_sendall(sock, b'test')
                result = bytearray()
                while len(result) < 4:
                    packet = await asyncio.wait_for(loop.sock_recv(sock, 4-len(result)), 3)
                    assert packet
                    result += packet
                assert result == b'pass'
                assert await asyncio.wait_for(finished, 3)
            finally:
                sock.close()

    asyncio.run(scenario())
