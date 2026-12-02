"""Proxy manager: deterministic protocol fixtures, no public proxy traffic."""
import asyncio
import hashlib
import hmac
import struct
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cleaner.smart_connect import (parse_proxy, parse_feed, normalize_sources, DEFAULT_SOURCES,
    ConnectOptions, ConnectionStore, SmartConnector, ProxyCache, CacheStore, ProxyConfigError,
    resolve_public, bootstrap_candidates, AUTO_PARALLELISM)
from cleaner.proxy_tls import make_hello, handshake, FakeTLSStream, CCS, read_record
from cleaner.proxy_web import capability, frame, frames, WebStream, WebSocket
from tests.test_smart_connect import FakeCache, FakeClient, P1, P2, SECRET, DD, resolved

EE='ee'+SECRET+'79616e6465782e7275'
WEB_LINK='tg://webproxy?server=example.org&secret='+DD
EE_LINK='tg://proxy?server=example.org&port=443&secret='+EE
AUTO=ConnectOptions('auto',public_consent=True)


def run(coro):return asyncio.run(coro)


def test_links_are_preserved_without_downgrade():
    web=parse_proxy(WEB_LINK);ee=parse_proxy(EE_LINK)
    assert (web.kind,web.port,web.secret)==('web',443,DD)
    assert ee.kind=='ee' and bytes.fromhex(ee.secret)[17:]==b'yandex.ru'
    assert parse_proxy('https://t.me/webproxy?server=example.org&secret='+DD)==web
    assert parse_proxy(web.link())==web and parse_proxy(ee.link())==ee
    assert parse_proxy('\ufeff'+EE_LINK+'\r\n')==ee
    assert parse_feed('\n'.join([WEB_LINK,EE_LINK,WEB_LINK]))==[web,ee]
    with pytest.raises(ProxyConfigError):parse_proxy(WEB_LINK+'&port=443')
    with pytest.raises(ProxyConfigError):parse_proxy(WEB_LINK.replace(DD,EE))


def test_source_settings_migrate_and_persist(tmp_path):
    import json
    p=tmp_path/'connection.dpapi'
    p.write_bytes(json.dumps({'mode':'auto','consent':True}).encode()[::-1])
    store=ConnectionStore(p,crypt=lambda d,e:d[::-1]); assert store.load().sources==DEFAULT_SOURCES
    opts=ConnectOptions('auto',public_consent=True,sources=('https://example.org/list.txt',))
    store.save(opts);assert store.load()==opts
    assert normalize_sources(['# comment',opts.sources[0],opts.sources[0],''])==opts.sources
    for url in ['http://example.org/list','https://127.0.0.1/list','https://local.internal/list','https://u:p@example.org/list','https://example.org:444/list']:
        with pytest.raises(ProxyConfigError):normalize_sources([url])
    cache=CacheStore(tmp_path/'cache.dpapi',crypt=lambda d,e:d[::-1]); assert cache.import_text(WEB_LINK+'\n'+EE_LINK)==2
    assert set(cache.load().endpoints)==set(parse_feed(WEB_LINK+'\n'+EE_LINK))
    assert any(p.kind=='ee' for p in bootstrap_candidates())


def test_web_resolution_preserves_hostname_and_pins_ip(monkeypatch):
    async def case():
        loop=asyncio.get_running_loop()
        monkeypatch.setattr(loop,'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('8.8.8.8',443))]))
        p=await resolve_public(parse_proxy(WEB_LINK))
        assert p.host=='example.org' and p.connect_ip=='8.8.8.8'
        monkeypatch.setattr(loop,'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('127.0.0.1',443))]))
        with pytest.raises(ProxyConfigError):await resolve_public(parse_proxy(WEB_LINK))
    run(case())


def test_scan_checks_every_unique_candidate_beyond_fast_limit():
    endpoints=[replace(P1,port=10000+i) for i in range(AUTO_PARALLELISM+3)]
    checked=[];clients=[];rows=[];sources=[]
    async def opener(p,api_id,api_hash,session,*,probe):
        assert probe and session=='' and p is not None
        checked.append(p)
        if p!=endpoints[-1]:raise TimeoutError()
        c=FakeClient();clients.append(c);return c,None
    def fetch(url):
        sources.append(url)
        if url==DEFAULT_SOURCES[2]:raise OSError()
        return endpoints if url==DEFAULT_SOURCES[0] else endpoints[:3]
    cache=FakeCache();manager=SmartConnector(cache,opener=opener,resolver=resolved,fetcher=fetch,bootstrap=lambda:[])
    result=run(manager.scan(AUTO,123,SECRET,row=rows.append))
    assert sources==list(DEFAULT_SOURCES) and checked==endpoints
    assert result['checked']==len(endpoints) and result['working']==1 and result['sources_failed']==1
    assert rows[-1]['status']=='ok' and all(SECRET not in str(r) for r in rows)
    assert clients[0].disconnected and cache.value.last==endpoints[-1]


def test_scan_stops_and_keeps_successful_candidate():
    stop=threading.Event(); cache=FakeCache(); seen=[]
    async def opener(p,*args,**kwargs):
        seen.append(p);return FakeClient(),None
    manager=SmartConnector(cache,opener=opener,resolver=resolved,fetcher=lambda *_:[P1,P2],bootstrap=lambda:[])
    result=run(manager.scan(AUTO,123,SECRET,stopped=stop.is_set,row=lambda row:stop.set()))
    assert result['cancelled'] and result['checked']==1 and cache.value.last==P1 and seen==[P1]


def test_scan_cancels_active_probe_and_runs_cleanup():
    async def case():
        stop=threading.Event();done=asyncio.Event()
        async def opener(*args,**kwargs):
            try:
                stop.set();await asyncio.sleep(10)
            finally:done.set()
        manager=SmartConnector(FakeCache(),opener=opener,resolver=resolved,fetcher=lambda *_:[P1],bootstrap=lambda:[])
        result=await manager.scan(AUTO,123,SECRET,stopped=stop.is_set)
        assert done.is_set() and result['cancelled'] and result['checked']==0
    run(case())


def test_scan_offline_seeds_without_direct_connection():
    async def opener(p,*args,**kwargs):
        assert p==P1;return FakeClient(),None
    def broken(*args):raise OSError()
    manager=SmartConnector(FakeCache(),opener=opener,resolver=resolved,fetcher=broken,bootstrap=lambda:[P1])
    result=run(manager.scan(AUTO,123,SECRET))
    assert result['working']==1 and result['sources_failed']==3


def test_faketls_hello_authentication_and_timestamp():
    key=bytes.fromhex(SECRET);timestamp=1700000000
    hello,rnd=make_hello(key,'yandex.ru',timestamp)
    assert len(hello)==517 and hello[11:43]==rnd and b'yandex.ru' in hello
    digest=hmac.digest(key,hello[:11]+bytes(32)+hello[43:],'sha256')
    assert rnd[:28]==digest[:28]
    assert int.from_bytes(rnd[28:],'little')^int.from_bytes(digest[28:],'little')==timestamp


@pytest.mark.parametrize('bad',[False,True])
def test_faketls_local_handshake_and_bidirectional_records(bad):
    key=bytes.fromhex(SECRET)
    async def case():
        finished=asyncio.Event()
        async def server(reader,writer):
            try:
                hello=await reader.readexactly(517)
                payload=b'\x02\x00\x00\x22\x03\x03'+bytes(32)
                resp=bytearray(b'\x16\x03\x03'+struct.pack('>H',len(payload))+payload+CCS+b'\x17\x03\x03\x00\x01x')
                resp[11:43]=b'!'*32 if bad else hmac.digest(key,hello[11:43]+resp,'sha256')
                writer.write(resp);await writer.drain()
                if not bad:
                    assert await reader.readexactly(6)==CCS
                    h,a=await read_record(reader);assert h[0]==23 and a==b'first'
                    writer.write(b'\x17\x03\x03\x00\x06answer');await writer.drain()
            finally:
                writer.close();await writer.wait_closed();finished.set()
        listener=await asyncio.start_server(server,'127.0.0.1',0)
        async with listener:
            r,w=await asyncio.open_connection('127.0.0.1',listener.sockets[0].getsockname()[1])
            try:
                if bad:
                    with pytest.raises(ConnectionError,match='authentication'):await handshake(r,w,key,'yandex.ru')
                else:
                    await handshake(r,w,key,'yandex.ru');stream=FakeTLSStream(r,w)
                    stream.write(b'first');await stream.drain();assert await stream.readexactly(6)==b'answer'
            finally:w.close();await w.wait_closed()
            await asyncio.wait_for(finished.wait(),2)
    run(asyncio.wait_for(case(),5))


def test_web_capability_vectors_and_malformed_frame():
    assert capability('proxy.example.com','000102030405060708090a0b0c0d0e0f')=='MHLEY5PmW1GWqJkSrlmJpvJUiLhBH_QKy6yKg8a0JPk'
    assert capability('proxy.example.com','dd000102030405060708090a0b0c0d0e0f')=='IpJrt3e7sKtzPyoXy6w-Zj6GGEvsvclN66JzQEfPYLA'
    assert list(frames(frame(2,1,b'abc')))==[(2,1,b'abc')]
    with pytest.raises(ConnectionError):list(frames(frame(2,1,b'abc')[:-1]))


@pytest.mark.parametrize('mode',['https','https-lanes','websocket','websocket-lanes'])
def test_web_relay_bootstrap_and_stream(mode):
    token='A'*43;bootstrap='B'*43;calls=[];sent=[];received=threading.Event();finish=threading.Event()
    class WS:
        async def send(self,data):sent.extend(frames(data))
        async def receive(self):
            if not received.is_set():received.set();return frame(2,1,b'answer')
            await asyncio.sleep(100)
        def close(self):finish.set()
        async def wait_closed(self):pass
    async def websocket(host,ip,protocol):
        assert host=='example.org' and ip=='8.8.8.8'
        assert protocol==('tproxy-lane-v1.'+token+'.1' if mode.endswith('-lanes') else 'tproxy-v1.'+token)
        return WS()
    def http(host,ip,method,path,body,headers,**kwargs):
        assert host=='example.org' and ip=='8.8.8.8'
        calls.append((method,path))
        if method=='GET':return 200,{},('const bootstrap="'+bootstrap+'";').encode()
        if method=='DELETE':finish.set();return 204,{},b''
        if path.endswith('/session'):
            assert headers['Authorization']=='Bearer '+bootstrap and list(frames(body))==[(16,0,b'\x01')]
            return 200,{'x-session-token':token,'x-carrier-mode':mode},frame(17)
        if path.endswith('/up'):
            if mode.endswith('-lanes'):assert headers['X-Lane-ID']=='1'
            sent.extend(frames(body));return 204,{'x-up-ack':headers['X-Up-Seq']},b''
        if path.endswith('/down'):
            if mode.endswith('-lanes'):assert headers['X-Lane-ID']=='1'
            if not received.is_set():received.set();return 200,{'x-down-cursor':'1'},frame(2,1,b'answer')
            finish.wait(0.1);return 204,{'x-down-cursor':'1'},b''
        raise AssertionError(path)
    async def case():
        stream=WebStream('example.org','8.8.8.8',DD,http=http,websocket=websocket)
        await stream.start()
        try:
            stream.write(b'hello');await stream.drain();assert await stream.readexactly(6)==b'answer'
            assert sent==[(1,1,b''),(2,1,b'hello')]
        finally:stream.close();await stream.wait_closed()
        assert ('DELETE','/api/v1/session') in calls
    run(asyncio.wait_for(case(),5))


def test_websocket_fragmentation_ping_and_client_masking():
    async def case():
        reader=asyncio.StreamReader();reader.feed_data(b'\x02\x02ab\x89\x01x\x80\x01c')
        writer=SimpleNamespace(write=Mock(),drain=AsyncMock())
        ws=WebSocket(reader,writer);assert await ws.receive()==b'abc'
        pong=writer.write.call_args.args[0];assert pong[:2]==b'\x8a\x81' and pong[6]^pong[2]==ord('x')
        await ws.send(b'hello');msg=writer.write.call_args.args[0]
        assert msg[:2]==b'\x82\x85' and bytes(b^msg[2+i%4] for i,b in enumerate(msg[6:]))==b'hello'
    run(case())


def test_proxy_dialog_paste_sources_scan_and_cancel(monkeypatch,tmp_path):
    import tkinter as tk
    from cleaner.ui import CleanerUI,PALETTES
    from cleaner.smart_connect_ui import ConnectionDialog
    try:root=tk.Tk()
    except tk.TclError as e:pytest.skip(str(e))
    try:
        monkeypatch.setattr('cleaner.smart_connect_ui.ConnectionStore',lambda:ConnectionStore(tmp_path/'c',crypt=lambda d,e:d[::-1]))
        app=CleanerUI.__new__(CleanerUI);app.root=root;app.p=PALETTES['light'];app.t=lambda ru,en:ru;app.busy=''
        app.worker=SimpleNamespace(smart_connect=SimpleNamespace(label=''));app._start=Mock(return_value=True)
        app.api_id_var=tk.StringVar(root,value='123');app.api_hash_var=tk.StringVar(root,value=SECRET)
        d=ConnectionDialog(app);root.update_idletasks()
        assert d.source_text.get('1.0','end-1c').splitlines()==list(DEFAULT_SOURCES)
        for link,kind in [(WEB_LINK,'web'),(EE_LINK,'ee')]:
            monkeypatch.setattr('cleaner.smart_connect_ui.read_clipboard_text',lambda _:link)
            d.paste_link();assert d.mode.get()=='mtproto' and parse_proxy(d.link.get()).kind==kind
        d.mode.set('auto');d._update_mode();d.consent.set(True);d.scan()
        assert d.testing and app._start.call_args.args[0]=='scan_proxies'
        d.scan_row({'index':1,'total':2,'label':'test','status':'ok','ms':123})
        assert len(d.scan_table.get_children())==1
        d.stop_scan();assert d.scan_stop.is_set()
        d.scan_result({'checked':1,'total':2,'working':1,'sources_failed':0,'cancelled':True})
        assert not d.testing and '1/2' in d.status.get()
        d.close()
    finally:root.destroy()
