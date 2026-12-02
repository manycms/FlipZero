"""Bounded HTTPS access with verified certificates and pinned public DNS.
Used only for explicitly configured list sources and WEB proxy relay requests.
No redirects, cookies, external scripts, or system proxy settings are used.
"""
from __future__ import annotations

import asyncio
import http.client
import ipaddress
import socket
import ssl
import time
from .version import APP_VERSION


def public_address(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_global and not a.is_multicast and not a.is_reserved and not a.is_unspecified
    except ValueError:
        return False


def resolve_host(host, port=443):
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(x[4][0] for x in infos))
    if not addresses or not all(public_address(x) for x in addresses):
        raise ConnectionError('Non-public proxy or source address')
    # Prefer IPv4 on systems without IPv6 connectivity.
    return sorted(addresses, key=lambda x: ':' in x)[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, timeout):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        raw = socket.create_connection((self.ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def request(host, ip, method, path, body=None, headers=None, *, timeout=10, limit=1024*1024):
    conn = PinnedHTTPS(host, ip, timeout)
    try:
        conn.request(method, path, body=body, headers={
            'User-Agent': f'FlipZero/{APP_VERSION}', 'Accept-Encoding': 'identity',
            'Connection': 'close', **(headers or {})})
        response = conn.getresponse()
        if response.status in (301,302,303,307,308):
            raise ConnectionError('HTTPS redirects are disabled')
        data=bytearray()
        deadline=time.monotonic()+timeout
        while len(data)<=limit:
            if time.monotonic()>deadline: raise TimeoutError('HTTPS read deadline')
            chunk=response.read1(min(65536,limit+1-len(data)))
            if not chunk:break
            data.extend(chunk)
        if len(data) > limit:
            raise ConnectionError('HTTPS response too large')
        return response.status, {k.lower(): v for k,v in response.getheaders()}, bytes(data)
    except http.client.HTTPException as exc:
        raise ConnectionError("Invalid HTTPS response") from None
    finally:
        conn.close()
