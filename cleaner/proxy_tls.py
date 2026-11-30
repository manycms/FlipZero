"""MTProxy Fake TLS handshake and record framing (not ordinary TLS).

ClientHello construction adapted from MIT-licensed MTProxy Checker,
commit 80224c93c47242575107c83eb603d675e49226e8. See vendor/THIRD_PARTY.md.
The inner MTProto encryption remains Telethon's responsibility.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519

CCS = b"\x14\x03\x03\x00\x01\x01"
MAX_RECORD = 18432


def make_hello(secret: bytes, domain: str, timestamp: int | None = None):
    if len(secret) != 16:
        raise ValueError("Invalid Fake TLS key")
    domain = domain.encode('ascii')
    if not domain or len(domain) > 253:
        raise ValueError("Invalid Fake TLS domain")
    greases = [(x & 0xF0) + 0x0A for x in os.urandom(7)]
    for i in range(1, len(greases), 2):
        if greases[i] == greases[i-1]:
            greases[i] ^= 0x10
    def grease(i):
        return bytes([greases[i]] * 2)
    def u16(n):
        return struct.pack('>H', n)
    out = bytearray(b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" + bytes(32))
    out += b"\x20" + os.urandom(32) + b"\x00\x22" + grease(0)
    out += (b"\x13\x01\x13\x02\x13\x03\xc0\x2b\xc0\x2f\xc0\x2c\xc0\x30"
            b"\xcc\xa9\xcc\xa8\xc0\x13\xc0\x14\x00\x9c\x00\x9d\x00\x2f"
            b"\x00\x35\x00\x0a\x01\x00\x01\x91")
    out += grease(2) + b"\x00\x00\x00\x00"
    out += u16(len(domain)+5) + u16(len(domain)+3) + b"\x00" + u16(len(domain)) + domain
    out += b"\x00\x17\x00\x00\xff\x01\x00\x01\x00\x00\x0a\x00\x0a\x00\x08" + grease(4)
    out += (b"\x00\x1d\x00\x17\x00\x18\x00\x0b\x00\x02\x01\x00\x00\x23\x00\x00"
            b"\x00\x10\x00\x0e\x00\x0c\x02\x68\x32\x08\x68\x74\x74\x70\x2f\x31"
            b"\x2e\x31\x00\x05\x00\x05\x01\x00\x00\x00\x00\x00\x0d\x00\x14\x00"
            b"\x12\x04\x03\x08\x04\x04\x01\x05\x03\x08\x05\x05\x01\x08\x06\x06"
            b"\x01\x02\x01\x00\x12\x00\x00\x00\x33\x00\x2b\x00\x29")
    out += grease(4) + b"\x00\x01\x00\x00\x1d\x00\x20"
    out += x25519.X25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    out += b"\x00\x2d\x00\x02\x01\x01\x00\x2b\x00\x0b\x0a" + grease(6)
    out += b"\x03\x04\x03\x03\x03\x02\x03\x01\x00\x1b\x00\x03\x02\x00\x02" + grease(3)
    out += b"\x00\x01\x00\x00\x15"
    padding = 517 - 2 - len(out)
    if padding < 0:
        raise ValueError("Fake TLS domain too long for ClientHello")
    out += u16(padding) + bytes(padding)
    digest = hmac.new(secret, out, hashlib.sha256).digest()
    stamp = int(time.time()) if timestamp is None else timestamp
    random = digest[:28] + struct.pack('<I', struct.unpack('<I', digest[28:])[0] ^ stamp)
    out[11:43] = random
    return bytes(out), random


async def read_record(reader):
    header = await reader.readexactly(5)
    length = int.from_bytes(header[3:5], 'big')
    if header[1:3] not in (b'\x03\x01', b'\x03\x03') or not 0 < length <= MAX_RECORD:
        raise ConnectionError('Invalid Fake TLS record')
    return header, await reader.readexactly(length)


async def handshake(reader, writer, secret, domain):
    hello, random = make_hello(secret, domain)
    writer.write(hello)
    await writer.drain()
    header, payload = await read_record(reader)
    if header[0] != 22 or len(payload) < 38:
        raise ConnectionError('Invalid Fake TLS ServerHello')
    ccs = await reader.readexactly(len(CCS))
    if ccs != CCS:
        raise ConnectionError('Invalid Fake TLS ChangeCipherSpec')
    app_head, app = await read_record(reader)
    if app_head[0] != 23:
        raise ConnectionError('Invalid Fake TLS server application record')
    response = bytearray(header + payload + ccs + app_head + app)
    actual = bytes(response[11:43])
    response[11:43] = bytes(32)
    expected = hmac.new(secret, random + response, hashlib.sha256).digest()
    if not hmac.compare_digest(actual, expected):
        raise ConnectionError('Fake TLS server authentication failed')


class FakeTLSStream:
    """StreamReader/Writer facade for Telethon's unchanged MTProxyIO."""
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.buffer = bytearray()
        self.first = True

    async def readexactly(self, n):
        if not 0 <= n <= 16 * 1024 * 1024:
            raise ConnectionError('Invalid MTProto read size')
        while len(self.buffer) < n:
            head, payload = await read_record(self.reader)
            if head[0] == 20 and payload == b'\x01':
                continue
            if head[0] != 23:
                raise ConnectionError('Unexpected Fake TLS record')
            self.buffer.extend(payload)
        result = bytes(self.buffer[:n])
        del self.buffer[:n]
        return result

    def write(self, data):
        if not data:
            return
        if self.first:
            self.writer.write(CCS)
            self.first = False
        for i in range(0, len(data), 1425):
            chunk = data[i:i+1425]
            self.writer.write(b'\x17\x03\x03' + struct.pack('>H', len(chunk)) + chunk)

    async def drain(self):
        await self.writer.drain()

    def close(self):
        self.writer.close()

    async def wait_closed(self):
        await self.writer.wait_closed()

    def at_eof(self):
        return not self.buffer and self.reader.at_eof()

    def get_extra_info(self, name, default=None):
        return self.writer.get_extra_info(name, default)
