"""Single-stream native WEB proxy carrier, per tproxy-server PROTOCOL.md v1.
No remote Javascript is run. TLS certificates are verified, and every request
uses the same pinned public address and configured host. Four carrier modes.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import ssl
import struct
from .proxy_https import request, resolve_host

WINDOW = 4 * 1024 * 1024
MAX_BATCH = 8 * 1024 * 1024
CHUNK = 64 * 1024
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}\Z')


def capability(host, secret):
    return base64.urlsafe_b64encode(hmac.digest(bytes.fromhex(secret),
        ('tdesktop-web-proxy-bridge-v1\n' + host).encode('ascii'), 'sha256')).decode().rstrip('=')


def frame(kind, sid=0, payload=b''):
    if len(payload) > 1024*1024:
        raise ConnectionError('WEB frame too large')
    return bytes([kind]) + sid.to_bytes(3, 'big') + struct.pack('>I',len(payload)) + payload


def frames(data):
    pos = 0
    count = 0
    while pos < len(data):
        if len(data)-pos < 8 or count >= 4096:
            raise ConnectionError('Invalid WEB batch')
        kind = data[pos]
        sid = int.from_bytes(data[pos+1:pos+4], 'big')
        n = int.from_bytes(data[pos+4:pos+8], 'big')
        pos += 8
        if n > 1024*1024 or pos+n > len(data):
            raise ConnectionError('Invalid WEB frame length')
        yield kind, sid, data[pos:pos+n]
        pos += n
        count += 1


class WebSocket:
    """Minimal binary RFC6455 client over ordinary verified TLS."""
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.lock = asyncio.Lock()

    @classmethod
    async def open(cls, host, ip, protocol):
        ctx = ssl.create_default_context()
        r,w = await asyncio.wait_for(asyncio.open_connection(ip,443,ssl=ctx,server_hostname=host),10)
        key = base64.b64encode(os.urandom(16)).decode()
        try:
            w.write((f'GET /api/v1/ws HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n'
                     f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n'
                     f'Origin: https://{host}\r\nSec-WebSocket-Protocol: {protocol}\r\n\r\n').encode('ascii'))
            await w.drain()
            head = (await asyncio.wait_for(r.readuntil(b'\r\n\r\n'),10)).decode('iso-8859-1')
            lines = head.split('\r\n')
            headers = {}
            for line in lines[1:]:
                if not line: continue
                k,v = line.split(':',1)
                if k.lower() in headers: raise ConnectionError('Duplicate WEB upgrade header')
                headers[k.lower()] = v.strip()
            expected = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            if (lines[0].split()[1] != '101' or headers.get('upgrade','').lower() != 'websocket'
                    or 'upgrade' not in [x.strip().lower() for x in headers.get('connection','').split(',')]
                    or headers.get('sec-websocket-accept') != expected
                    or headers.get('sec-websocket-protocol') != protocol
                    or 'sec-websocket-extensions' in headers):
                raise ConnectionError('WEB websocket upgrade refused')
            return cls(r,w)
        except (ValueError, IndexError, UnicodeError, asyncio.LimitOverrunError) as exc:
            w.close()
            raise ConnectionError("Invalid WEB websocket response") from None
        except BaseException:
            w.close()
            raise

    async def send(self, data, opcode=2):
        if len(data) > MAX_BATCH or (opcode >= 8 and len(data)>125):
            raise ConnectionError('WEB websocket message too large')
        n = len(data)
        size = bytes([0x80|n]) if n<126 else (b'\xfe'+struct.pack('>H',n) if n<65536 else b'\xff'+struct.pack('>Q',n))
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i%4] for i,b in enumerate(data))
        async with self.lock:
            self.writer.write(bytes([0x80|opcode])+size+mask+masked)
            await self.writer.drain()

    async def receive(self):
        parts = bytearray()
        active = False
        while True:
            a,b = await self.reader.readexactly(2)
            fin,op = bool(a&128),a&15
            if a&112 or b&128:
                raise ConnectionError('Invalid WEB websocket frame')
            n = b&127
            if n==126: n=int.from_bytes(await self.reader.readexactly(2),'big')
            elif n==127: n=int.from_bytes(await self.reader.readexactly(8),'big')
            if n>MAX_BATCH or len(parts)+n>MAX_BATCH or (op>=8 and (not fin or n>125)):
                raise ConnectionError('WEB websocket frame too large')
            data = await self.reader.readexactly(n)
            if op==8:
                raise ConnectionError('WEB websocket closed')
            if op==9:
                await self.send(data,10)
                continue
            if op==10: continue
            if op==2 and not active: active=True
            elif op!=0 or not active: raise ConnectionError('Expected WEB binary message')
            parts.extend(data)
            if fin: return bytes(parts)

    def close(self): self.writer.close()
    async def wait_closed(self): await self.writer.wait_closed()


class WebStream:
    """One logical MTProxy stream per relay session; no application-level replay."""
    def __init__(self, host, ip, secret, *, http=request, websocket=WebSocket.open):
        self.host,self.ip,self.secret=host,ip,secret
        self.http,self.websocket=http,websocket
        self.token=''; self.mode=''; self.ws=None
        self.seq=1; self.cursor=0; self.sid=1
        self.buffer=bytearray(); self.pending=bytearray()
        self.window=WINDOW; self.recv_credit=WINDOW; self.consumed=0
        self.closed=False; self.failure=None; self.task=None
        self.ready=asyncio.Event(); self.credit=asyncio.Event(); self.up_lock=asyncio.Lock()

    async def _http(self, method,path,body=None,headers=None,timeout=10,limit=MAX_BATCH):
        return await asyncio.to_thread(self.http,self.host,self.ip,method,path,body,
            {'Origin':'https://'+self.host, **(headers or {})},timeout=timeout,limit=limit)

    def auth(self): return {'Authorization':'Bearer '+self.token, 'Content-Type':'application/octet-stream'}

    async def start(self):
        cap=capability(self.host,self.secret)
        status,_,body=await self._http('GET','/?bridge='+cap,limit=512*1024)
        if status!=200: raise ConnectionError('WEB bridge unavailable')
        # Read only a bearer value, not executable Javascript. Reference bridge
        # contains it in the Authorization header literal.
        match=re.search(rb'\bbootstrap\s*=\s*[\"\']([A-Za-z0-9_-]{43})[\"\']',body)
        if not match:
            match=re.search(rb'Bearer\s+([A-Za-z0-9_-]{43})(?![A-Za-z0-9_-])',body)
        if not match: raise ConnectionError('WEB bridge bootstrap missing')
        bootstrap=match.group(1).decode('ascii')
        status,headers,body=await self._http('POST','/api/v1/session',frame(0x10,payload=b'\x01'),
                {'Authorization':'Bearer '+bootstrap,'Content-Type':'application/octet-stream'},limit=4096)
        token=headers.get('x-session-token','')
        if status!=200 or not TOKEN.fullmatch(token) or list(frames(body))!=[(0x11,0,b'')]:
            raise ConnectionError('WEB relay handshake rejected')
        self.token=token
        self.mode=headers.get('x-carrier-mode','https')
        if self.mode not in ('https','https-lanes','websocket','websocket-lanes'):
            raise ConnectionError('Unsupported WEB carrier mode')
        if self.mode.startswith('websocket'):
            protocol=('tproxy-lane-v1.'+token+'.1' if self.mode.endswith('-lanes') else 'tproxy-v1.'+token)
            self.ws=await self.websocket(self.host,self.ip,protocol)
        await self._send(frame(1,self.sid))
        self.task=asyncio.create_task(self._receive_loop())
        return self

    async def _send(self,data):
        if self.closed: raise ConnectionError('WEB stream closed')
        if self.ws:
            await self.ws.send(data)
            return
        async with self.up_lock:
            h={**self.auth(),'X-Up-Seq':str(self.seq)}
            if self.mode.endswith('-lanes'): h['X-Lane-ID']='1'
            # Never replay an ambiguous network error. Only retry explicit 503.
            for _ in range(3):
                status,headers,_=await self._http('POST','/api/v1/up',data,h,limit=4096)
                if status==204:
                    if headers.get('x-up-ack')!=str(self.seq): raise ConnectionError('WEB uplink acknowledgement mismatch')
                    self.seq+=1
                    return
                if status!=503: break
                await asyncio.sleep(1)
            raise ConnectionError('WEB uplink unavailable')

    async def _receive_loop(self):
        try:
            while not self.closed:
                if self.ws:
                    data=await self.ws.receive()
                else:
                    h={'Authorization':'Bearer '+self.token,'X-Down-Cursor':str(self.cursor)}
                    if self.mode.endswith('-lanes'): h['X-Lane-ID']='1'
                    status,headers,data=await self._http('POST','/api/v1/down',b'',h,timeout=45)
                    if status==503:
                        await asyncio.sleep(1); continue
                    if status not in (200,204): raise ConnectionError('WEB downlink unavailable')
                    cursor=headers.get('x-down-cursor','')
                    if not cursor.isdigit(): raise ConnectionError('Missing WEB downlink cursor')
                    expected=self.cursor+(status==200)
                    if int(cursor)!=expected or (status==204 and data): raise ConnectionError('Invalid WEB cursor')
                    self.cursor=expected
                    if headers.get('x-lane-closed')=='1': raise ConnectionError('WEB lane closed')
                for kind,sid,payload in frames(data):
                    if kind==2 and sid==1 and 0<len(payload)<=self.recv_credit:
                        self.recv_credit-=len(payload); self.buffer.extend(payload); self.ready.set()
                    elif kind==4 and sid==1 and len(payload)==4:
                        amount=int.from_bytes(payload,'big')
                        if not 0<amount<=WINDOW-self.window: raise ConnectionError('Invalid WEB credit')
                        self.window+=amount; self.credit.set()
                    elif kind==5 and sid==0 and not self.mode.endswith('-lanes'):
                        await self._send(frame(6,0,payload))
                    elif kind in (3,0x1f): raise ConnectionError('WEB relay closed stream')
                    else: raise ConnectionError('Unexpected WEB relay frame')
        except asyncio.CancelledError:
            raise
        except Exception:
            self.failure=ConnectionError('WEB relay connection lost')
        finally:
            self.ready.set();self.credit.set()

    def _check(self):
        if self.failure: raise self.failure
        if self.closed: raise ConnectionError('WEB stream closed')

    async def readexactly(self,n):
        if not 0<=n<=16*1024*1024: raise ConnectionError('Invalid WEB read size')
        result=bytearray()
        while len(result)<n:
            self._check()
            if not self.buffer:
                self.ready.clear()
                await self.ready.wait()
                continue
            take=min(n-len(result),len(self.buffer))
            result.extend(self.buffer[:take]); del self.buffer[:take]
            self.consumed+=take
            if self.consumed>=CHUNK or self.recv_credit==0:
                amount=self.consumed;self.consumed=0;self.recv_credit+=amount
                await self._send(frame(4,1,struct.pack('>I',amount)))
        return bytes(result)

    def write(self,data):
        self._check()
        if len(self.pending)+len(data)>16*1024*1024: raise ConnectionError('WEB send buffer full')
        self.pending.extend(data)

    async def drain(self):
        while self.pending:
            self._check()
            if not self.window:
                self.credit.clear(); await asyncio.wait_for(self.credit.wait(),30); continue
            n=min(len(self.pending),self.window,CHUNK)
            data=bytes(self.pending[:n]); del self.pending[:n]; self.window-=n
            await self._send(frame(2,1,data))

    def close(self):
        self.closed=True
        if self.task: self.task.cancel()
        if self.ws: self.ws.close()
        self.ready.set();self.credit.set()

    async def wait_closed(self):
        if self.task:
            await asyncio.gather(self.task,return_exceptions=True)
        if self.ws:
            try: await asyncio.wait_for(self.ws.wait_closed(),2)
            except Exception: pass
        if self.token:
            token=self.token; self.token=''
            try: await self._http('DELETE','/api/v1/session',headers={'Authorization':'Bearer '+token},timeout=2,limit=4096)
            except Exception: pass

    def at_eof(self): return self.closed or self.failure is not None
    def get_extra_info(self,name,default=None): return default
