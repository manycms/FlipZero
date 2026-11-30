"""Telethon 1.x adapters. Loaded lazily; existing Telethon handles MTProto.
Override the connect step, not the encryption or RPC implementation.
"""
from __future__ import annotations
import asyncio
from telethon.network.connection.tcpmtproxy import TcpMTProxy, ConnectionTcpMTProxyRandomizedIntermediate
from telethon.network.connection.tcpintermediate import IntermediatePacketCodec, RandomizedIntermediatePacketCodec
from .proxy_tls import FakeTLSStream, handshake
from .proxy_web import WebStream
from .proxy_https import resolve_host


async def _close(stream):
    stream.close()
    try: await asyncio.wait_for(stream.wait_closed(),4)
    except Exception: pass


class FakeTLSConnection(ConnectionTcpMTProxyRandomizedIntermediate):
    def __init__(self,ip,port,dc_id,*,loggers,proxy=None,local_addr=None):
        host,port,secret=proxy
        raw=bytes.fromhex(secret)
        if len(raw)<18 or raw[0]!=0xee: raise ValueError('Invalid Fake TLS secret')
        self._tls_key=raw[1:17]
        self._tls_domain=raw[17:].decode('ascii')
        super().__init__(ip,port,dc_id,loggers=loggers,proxy=(host,port,'dd'+self._tls_key.hex()),local_addr=local_addr)

    async def _connect(self,timeout=None,ssl=None):
        reader,writer=await asyncio.wait_for(asyncio.open_connection(self._ip,self._port),timeout or 10)
        stream=FakeTLSStream(reader,writer)
        try:
            await asyncio.wait_for(handshake(reader,writer,self._tls_key,self._tls_domain),timeout or 10)
            self._reader=self._writer=stream
            self._codec=self.packet_codec(self)
            self._init_conn()
            await self._writer.drain()
        except BaseException:
            await _close(stream)
            raise


class WebProxyConnection(TcpMTProxy):
    packet_codec=RandomizedIntermediatePacketCodec
    def __init__(self,ip,port,dc_id,*,loggers,proxy=None,local_addr=None):
        host,port,secret,pinned=proxy
        raw=bytes.fromhex(secret)
        if port!=443 or not (len(raw)==16 or len(raw)==17 and raw[0]==0xdd):
            raise ValueError('Invalid WEB secret')
        self._web_host,self._web_secret,self._web_ip=host,secret,pinned
        self.packet_codec=RandomizedIntermediatePacketCodec if len(raw)==17 else IntermediatePacketCodec
        super().__init__(ip,port,dc_id,loggers=loggers,proxy=(host,443,secret),local_addr=local_addr)

    async def _connect(self,timeout=None,ssl=None):
        ip=self._web_ip or await asyncio.wait_for(asyncio.to_thread(resolve_host,self._web_host),5)
        stream=WebStream(self._web_host,ip,self._web_secret)
        try:
            await asyncio.wait_for(stream.start(),timeout or 15)
            self._reader=self._writer=stream
            self._codec=self.packet_codec(self)
            self._init_conn()
            await self._writer.drain()
        except BaseException:
            await _close(stream)
            raise
