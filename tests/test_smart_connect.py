"""Smart Connect regression tests; never contacts live Telegram or public proxies."""
from __future__ import annotations

import asyncio
import base64
import os
import queue
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cleaner.smart_connect import (
    Endpoint, ConnectOptions, ConnectionStore, CacheStore, ProxyCache, ProxyConfigError,
    SmartConnectionError, SmartConnector, client_kwargs, parse_proxy, parse_feed,
    resolve_public, AUTO_PARALLELISM, MAX_CACHE, network_error, DEFAULT_SOURCES,
)
from cleaner.service import TelegramWorker, safe_error

SECRET = '12' * 16
DD = 'dd' + SECRET
P1 = Endpoint('dd', '8.8.8.8', 443, DD)
P2 = Endpoint('classic', '1.1.1.1', 443, SECRET)
P3 = Endpoint('dd', '9.9.9.9', 8443, DD)
AUTO = ConnectOptions('auto', public_consent=True)


def run(coro):
    return asyncio.run(coro)


def link(host='example.org', port=443, secret=SECRET):
    return f'https://t.me/proxy?server={host}&port={port}&secret={secret}'


@pytest.mark.parametrize('raw,kind', [(SECRET, 'classic'), (DD, 'dd'),
    (base64.urlsafe_b64encode(bytes.fromhex(SECRET)).decode().rstrip('='), 'classic'),
    (base64.urlsafe_b64encode(bytes.fromhex(DD)).decode().rstrip('='), 'dd')])
def test_parse_mtproto_formats_and_roundtrip(raw, kind):
    proxy = parse_proxy(link(secret=raw))
    assert proxy.kind == kind
    assert proxy.secret == (DD if kind == 'dd' else SECRET)
    assert proxy.host == 'example.org' and proxy.port == 443
    assert parse_proxy(proxy.link()) == proxy
    assert proxy.secret not in repr(proxy)


def test_socks_uri_and_telegram_links():
    p = parse_proxy('socks5://name:pass%40word@127.0.0.1:1080')
    assert p == Endpoint('socks5', '127.0.0.1', 1080, username='name', password='pass@word')
    assert 'pass@word' not in repr(p)
    assert parse_proxy(p.link()) == p
    assert parse_proxy('tg://socks?server=localhost&port=9050').kind == 'socks5'
    assert parse_proxy('https://t.me/socks?server=localhost&port=9050').port == 9050


@pytest.mark.parametrize('invalid', [
    'https://not-t.me/proxy?server=example.org&port=443&secret=' + SECRET,
    'https://t.me/proxy?server=example.org&port=0&secret=' + SECRET,
    'https://t.me/proxy?server=example.org&port=65536&secret=' + SECRET,
    'https://t.me/proxy?server=example.org&port=443&port=80&secret=' + SECRET,
    'https://t.me/proxy?server=example.org&port=443&secret=' + SECRET + '&bad=x',
    'https://t.me/proxy?server=127.1&port=443&secret=' + SECRET,
    'https://t.me/proxy?server=example.org&port=443&secret=wrong',
    'http://t.me/proxy?server=example.org&port=443&secret=' + SECRET,
    'socks5://user:pass%0Aword@localhost:1080',
    'socks5://user:pass@localhost:1080/path',
    'tg://proxy?server=example.org&port=443&secret=' + 'ee' + SECRET + '00',
])
def test_invalid_links_fail_closed_without_echoing_secrets(invalid):
    with pytest.raises(ProxyConfigError) as err:
        parse_proxy(invalid)
    assert invalid not in str(err.value)
    assert SECRET not in str(err.value)


def test_faketls_recognised_without_downgrade():
    secret='ee'+SECRET+'6578616d706c652e636f6d'
    p=parse_proxy(link(secret=secret))
    assert p.kind=='ee' and p.secret==secret and parse_proxy(p.link())==p


def test_default_direct_and_explicit_public_consent(tmp_path):
    store = ConnectionStore(tmp_path/'connection.dpapi', crypt=lambda data, encrypt: data[::-1])
    assert store.load() == ConnectOptions()
    with pytest.raises(ProxyConfigError):
        store.save(ConnectOptions('auto'))
    assert not store.path.exists()
    store.save(AUTO)
    assert store.load() == AUTO
    store.save(ConnectOptions('mtproto', link(secret=DD)))
    opts = store.load()
    assert opts.mode == 'mtproto' and parse_proxy(opts.link).secret == DD
    assert DD.encode() not in store.path.read_bytes()
    assert 'auth.dpapi' not in {p.name for p in tmp_path.iterdir()}


def test_corrupt_options_do_not_fall_back_to_direct(tmp_path):
    path = tmp_path/'connection.dpapi'
    path.write_bytes(b'bad')
    store = ConnectionStore(path, crypt=lambda data, encrypt: data)
    with pytest.raises(SmartConnectionError):
        store.load()
    store.save(ConnectOptions())
    assert store.load() == ConnectOptions()


def test_mode_mismatch_refused():
    with pytest.raises(ProxyConfigError):
        ConnectOptions('mtproto', 'socks5://127.0.0.1:1080').validate()
    with pytest.raises(ProxyConfigError):
        ConnectOptions('socks5', link()).validate()


def test_feed_filters_private_duplicate_and_socks():
    lines = [P1.link(), P1.link(), P2.link(), link('127.0.0.1'), link('192.168.1.1'),
             link('169.254.169.254'), link('224.0.0.1'), link('router.local'),
             'socks5://1.1.1.1:1080', link(secret='ee' + SECRET + '6578616d706c652e636f6d'), '<script>']
    assert parse_feed('\n'.join(lines)) == [P1, P2, parse_proxy(lines[-2])]


def test_downloaded_hostname_pinned_and_mixed_private_rejected(monkeypatch):
    async def scenario():
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, 'getaddrinfo', AsyncMock(return_value=[(2, 1, 6, '', ('8.8.8.8', 443))]))
        p = await resolve_public(replace(P1, host='public.example.org'))
        assert p.host == '8.8.8.8'
        monkeypatch.setattr(loop, 'getaddrinfo', AsyncMock(return_value=[(2, 1, 6, '', ('8.8.8.8', 443)),
                                                                       (2, 1, 6, '', ('127.0.0.1', 443))]))
        with pytest.raises(ProxyConfigError):
            await resolve_public(replace(P1, host='mixed.example.org'))
        with pytest.raises(ProxyConfigError):
            await resolve_public(replace(P1, host='10.1.2.3'))
    run(scenario())


class FakeCache:
    def __init__(self, value=None):
        self.value = value or ProxyCache()
        self.saves = 0
    def load(self):
        return ProxyCache(self.value.updated, list(self.value.endpoints), self.value.last)
    def save(self, data):
        self.value = data
        self.saves += 1


class FakeClient:
    def __init__(self, session='session'):
        self.disconnected = False
        self.session = SimpleNamespace(save=lambda: session)
    def is_connected(self):
        return not self.disconnected
    async def disconnect(self):
        self.disconnected = True


async def resolved(p):
    return p


def test_direct_mode_never_uses_public_lists_or_proxy(tmp_path):
    calls=[]
    async def opener(p, api_id, api_hash, session, *, probe):
        calls.append((p, session, probe))
        return FakeClient(session), SimpleNamespace(first_name='Test')
    cache = FakeCache()
    manager = SmartConnector(cache, opener=opener, resolver=resolved,
                             fetcher=lambda *_: pytest.fail('must not fetch in direct mode'))
    result=run(manager.connect(ConnectOptions(), 123, SECRET, 'saved-session'))
    assert result.user.first_name == 'Test' and calls == [(None,'saved-session',False)]
    assert cache.saves == 0


def test_manual_mode_never_leaks_to_direct_on_failure():
    seen=[]
    async def opener(p,*args,**kwargs):
        seen.append(p)
        raise TimeoutError('secret-not-for-log')
    manager=SmartConnector(FakeCache(), opener=opener, resolver=resolved,
                           fetcher=lambda *_: pytest.fail('no public feed in manual mode'))
    with pytest.raises(SmartConnectionError) as err:
        run(manager.connect(ConnectOptions('mtproto', P1.link()),123,SECRET,'session'))
    assert seen == [P1]
    assert 'secret-not-for-log' not in str(err.value)


def test_auto_switches_after_rpc_failure_and_remembers_last():
    seen=[]; reports=[]
    async def opener(p, api_id, api_hash, session, *, probe):
        seen.append((p, session))
        if p==P1:
            raise TimeoutError('RPC timed out')
        return FakeClient(session), SimpleNamespace(first_name='Test')
    cache=FakeCache(ProxyCache(time.time(),[P1,P2],P1))
    manager=SmartConnector(cache, opener=opener,resolver=resolved,
                           fetcher=lambda *_: pytest.fail('fresh cache is sufficient'),report=reports.append,bootstrap=lambda:[])
    result=run(manager.connect(AUTO,123,SECRET,'session'))
    assert seen==[(P1,'session'),(P2,''),(P2,'session')]
    assert result.endpoint==P2 and result.attempts==2
    assert cache.value.last==P2
    assert all(DD not in line and SECRET not in line for line in reports)
    seen.clear()
    manager2=SmartConnector(cache, opener=opener,resolver=resolved,
                            fetcher=lambda *_: pytest.fail('remembered route works'),bootstrap=lambda:[])
    assert run(manager2.connect(AUTO,123,SECRET,'session')).endpoint==P2
    assert seen==[(P2,'session')]


def test_auto_downloads_both_tiers_and_never_uses_unconsented_direct():
    feeds=[]; calls=[]
    def fetch(path):
        feeds.append(path)
        return [P1] if path==DEFAULT_SOURCES[0] else [P2]
    async def opener(p,*args,**kwargs):
        calls.append(p)
        raise TimeoutError()
    cache=FakeCache()
    manager=SmartConnector(cache, opener=opener,resolver=resolved,fetcher=fetch, bootstrap=lambda: [])
    with pytest.raises(SmartConnectionError,match='No working proxy'):
        run(manager.connect(AUTO,123,SECRET,'session'))
    assert set(feeds)==set(DEFAULT_SOURCES)
    assert calls==[P1,P2] and None not in calls
    assert len(cache.value.endpoints)==2


def test_bad_public_feed_preserves_old_cache():
    async def opener(p,*args,**kwargs):
        return FakeClient(), SimpleNamespace(first_name='Test')
    cache=FakeCache(ProxyCache(1,[P1],None))
    manager=SmartConnector(cache, opener=opener,resolver=resolved,fetcher=lambda *_: [],bootstrap=lambda:[])
    assert run(manager.connect(AUTO,123,SECRET,'session')).endpoint==P1
    assert cache.value.updated==1 and cache.value.endpoints==[P1]


def test_auto_exhausts_unique_candidates_without_the_old_eight_attempt_cap():
    endpoints=[replace(P1,port=10000+n) for n in range(50)]
    called=[]
    async def opener(p,*args,**kwargs):
        called.append(p)
        raise TimeoutError()
    manager=SmartConnector(FakeCache(ProxyCache(1,endpoints)),opener=opener,resolver=resolved,
                           fetcher=lambda *_: [],bootstrap=lambda:[])
    with pytest.raises(SmartConnectionError,match='проверено: 50 из 50'):
        run(manager.connect(AUTO,123,SECRET,'session'))
    assert len(called)==len(endpoints) and set(called)==set(endpoints)


def test_auto_does_not_switch_on_telegram_flood_or_auth_errors():
    class FloodWaitError(Exception): pass
    seen=[]
    async def opener(p,*args,**kwargs):
        seen.append(p)
        raise FloodWaitError()
    manager=SmartConnector(FakeCache(ProxyCache(time.time(),[P1,P2])),opener=opener,resolver=resolved,bootstrap=lambda:[])
    with pytest.raises(FloodWaitError):
        run(manager.connect(AUTO,123,SECRET,'session'))
    assert P1 in seen and set(seen)<={P1,P2}


def test_expired_session_not_replaced_by_unauthorised_proxy():
    clients=[]; called=[]
    async def opener(p,api_id,api_hash,session,*,probe):
        c=FakeClient();clients.append(c);called.append((p,session,probe))
        return c,None
    manager=SmartConnector(FakeCache(ProxyCache(time.time(),[P1,P2])),opener=opener,resolver=resolved,bootstrap=lambda:[])
    with pytest.raises(SmartConnectionError,match='Sign in again'):
        run(manager.connect(AUTO,123,SECRET,'session',require_authorized=True))
    assert [entry for entry in called if not entry[2]]==[(P1,'session',False)]
    assert all(c.disconnected for c in clients)


def test_probe_does_not_persist_a_session_or_change_selected_mode():
    seen=[]
    async def opener(p, api_id, api_hash, session, *, probe):
        seen.append((session,probe))
        return FakeClient(),None
    cache=FakeCache()
    manager=SmartConnector(cache,opener=opener,resolver=resolved,fetcher=lambda *_:[P1], bootstrap=lambda: [])
    result=run(manager.connect(AUTO,123,SECRET,'',probe=True,refresh=True))
    assert seen==[('',True)] and result.user is None
    assert manager.mode=='direct' and cache.saves==0
    run(result.client.disconnect())


def test_cache_roundtrip_separate_from_auth(tmp_path):
    store=CacheStore(tmp_path/'proxy-cache.dpapi',crypt=lambda data,encrypt:data[::-1])
    store.save(ProxyCache(123,[P1,P2],P1))
    assert store.load()==ProxyCache(123,[P1,P2],P1)
    assert DD.encode() not in store.path.read_bytes()


def test_worker_network_failure_never_replays_marking_and_switches_before_next_op():
    async def scenario():
        old=FakeClient('same-session'); new=FakeClient('same-session')
        calls=[]
        async def opener(p, api_id, api_hash, session, *, probe):
            assert old.disconnected
            calls.append(('probe' if probe else 'connect', p, session))
            return (FakeClient() if probe else new), SimpleNamespace(first_name='Test')
        manager=SmartConnector(FakeCache(ProxyCache(time.time(),[P1,P2],P1)),opener=opener,resolver=resolved,bootstrap=lambda:[])
        manager.mode='auto'; manager.options=AUTO; manager.authorized=True; manager.active=P1
        worker=TelegramWorker.__new__(TelegramWorker)
        worker.smart_connect=manager; worker.client=old; worker._connection_lock=asyncio.Lock()
        worker._connection_credentials=(123,SECRET); worker._cooldown_until=0
        worker.secrets=SimpleNamespace(load=lambda:{'session':'same-session'},save_session=Mock())
        async def mark(ids):
            calls.append(('mark', tuple(ids)))
            raise TimeoutError('network')
        async def read():
            assert worker.client is new
            calls.append(('read',))
            return {'ok':True}
        worker._op_mark_read=mark; worker._op_list_dialogs=read
        with pytest.raises(TimeoutError):
            await worker._dispatch('mark_read',['1'])
        assert calls==[('mark',('1',))]
        assert manager.needs_switch
        assert await worker._dispatch('list_dialogs')=={'ok':True}
        assert calls==[('mark',('1',)),('probe',P2,''),('connect',P2,'same-session'),('read',)]
        worker.secrets.save_session.assert_not_called()
    run(scenario())


def test_worker_flood_cooldown_does_not_rotate_proxies():
    async def scenario():
        worker=TelegramWorker.__new__(TelegramWorker)
        worker.smart_connect=SmartConnector(FakeCache())
        worker.smart_connect.mode='auto';worker.smart_connect.authorized=True;worker.smart_connect.needs_switch=True
        worker._connection_lock=asyncio.Lock();worker.client=FakeClient();worker._cooldown_until=time.monotonic()+120
        worker.smart_connect.connect=AsyncMock()
        with pytest.raises(Exception,match='cooldown'):
            await worker._dispatch('list_dialogs')
        worker.smart_connect.connect.assert_not_awaited()
    run(scenario())


@pytest.mark.parametrize("parent_withdrawn", [False, True], ids=["visible-parent", "hidden-parent"])
def test_ui_connection_dialog_opens_and_validates_without_network(monkeypatch, tmp_path, parent_withdrawn):
    import tkinter as tk
    from cleaner.ui import CleanerUI, PALETTES
    from cleaner.smart_connect_ui import ConnectionDialog
    from cleaner.smart_connect import ConnectionStore
    try:
        root=tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        # A transient Toplevel can remain unmapped until its parent is shown.
        # Exercise both states, without relying on native Windows paint timing.
        root.geometry('1000x760+0+0')
        if parent_withdrawn:
            root.withdraw()
        root.update()
        monkeypatch.setattr('cleaner.smart_connect_ui.ConnectionStore',lambda:ConnectionStore(tmp_path/'connection.dpapi',crypt=lambda d,e:d[::-1]))
        app=CleanerUI.__new__(CleanerUI)
        app.root=root;app.p=PALETTES['light'];app.t=lambda ru,en:ru;app.busy=''
        app.worker=SimpleNamespace(smart_connect=SimpleNamespace(label=''))
        app.api_id_var=tk.StringVar(root,value='123');app.api_hash_var=tk.StringVar(root,value=SECRET)
        app._start=Mock(return_value=True);app._connect=Mock(return_value=True);app._set_status=Mock();app._stop_connection=Mock()
        dialog=ConnectionDialog(app);root.update_idletasks()
        assert dialog.mode.get()=='auto'
        assert not dialog.advanced_open
        assert dialog.advanced.winfo_manager()==''
        assert dialog.advanced not in dialog.auto.pack_slaves()
        assert dialog.save_button.cget('text')=='Найти и подключить'
        dialog.primary_action()
        app._connect.assert_not_called()
        dialog.consent.set(True);dialog.primary_action()
        assert dialog.testing and dialog.connecting and dialog.save_button.cget('text')=='Остановить'
        app._connect.assert_called_once();app._start.assert_not_called()
        dialog.primary_action();app._stop_connection.assert_called_once()
        dialog.connection_finished(error='stopped');assert not dialog.testing and not dialog.closed
        # Check the real button and Tk geometry-manager contract. winfo_ismapped
        # describes native mapping, not whether a frame was packed correctly.
        assert str(dialog.advanced_button.cget('state'))=='normal'
        dialog.advanced_button.invoke()
        root.update_idletasks()
        assert dialog.advanced_open
        assert dialog.advanced.winfo_manager()=='pack'
        assert dialog.advanced in dialog.auto.pack_slaves()
        assert dialog.advanced.pack_info()['in']==dialog.auto
        assert dialog.advanced_button.cget('text').endswith('-')
        assert dialog.source_text.get('1.0','end-1c').splitlines()==list(DEFAULT_SOURCES)
        dialog.advanced_button.invoke()
        assert not dialog.advanced_open
        assert dialog.advanced.winfo_manager()==''
        assert dialog.advanced not in dialog.auto.pack_slaves()
        assert dialog.advanced_button.cget('text').endswith('+')
        dialog.advanced_button.invoke()
        assert dialog.advanced_open and dialog.advanced in dialog.auto.pack_slaves()
        dialog.mode.set('mtproto');dialog.link.set(P1.link());dialog._update_mode();dialog.save()
        assert not dialog.closed and dialog.connecting and app._connect.call_count==2
        dialog.connection_finished();assert dialog.closed
        assert ConnectionStore(tmp_path/'connection.dpapi',crypt=lambda d,e:d[::-1]).load().mode=='mtproto'
    finally:
        root.destroy()


def test_real_telethon_adapter_instantiates_all_supported_transports():
    # Windows release must exercise the actual installed dependency, not just mocks.
    # Linux source-review sandbox may not have network access to install wheels.
    try:
        from telethon import TelegramClient, connection
        from telethon.sessions import StringSession
        from python_socks.async_.asyncio import Proxy
    except ImportError as exc:
        if os.name=='nt':
            pytest.fail('Required release dependencies missing: '+str(exc))
        pytest.skip('Telethon/python-socks not installed in offline review environment')
    async def scenario():
        from cleaner.proxy_transports import FakeTLSConnection, WebProxyConnection
        ee=Endpoint('ee','example.org',443,'ee'+SECRET+'6578616d706c652e636f6d')
        web=Endpoint('web','example.org',443,DD)
        endpoints=[None,P1,P2,ee,web,Endpoint('socks5','127.0.0.1',1080,username='u',password='p')]
        for p in endpoints:
            kwargs=client_kwargs(p)
            client=TelegramClient(StringSession(),123,SECRET,**kwargs)
            assert client is not None
            if p==P1:
                assert kwargs['connection'] is connection.ConnectionTcpMTProxyRandomizedIntermediate
            elif p==P2:
                assert kwargs['connection'] is connection.ConnectionTcpMTProxyAbridged
            elif p is None:
                assert kwargs=={}
            elif p==ee or p==web:
                from collections import defaultdict
                import logging
                cls=FakeTLSConnection if p==ee else WebProxyConnection
                assert kwargs['connection'] is cls
                adapter=cls('149.154.167.51',443,2,loggers=defaultdict(lambda: logging.getLogger('proxy-test')),proxy=kwargs['proxy'])
                assert adapter._secret==bytes.fromhex(SECRET)
            else:
                assert kwargs['proxy']['proxy_type']=='socks5'
            await client.disconnect()
    run(scenario())


def test_error_messages_are_redacted():
    assert 'secret' not in safe_error(TimeoutError('secret'))
    assert network_error(TimeoutError())
    assert not network_error(ValueError('bad API credentials'))


def test_failed_mark_stops_before_touching_other_chats(monkeypatch):
    import sys
    import types
    from tests.test_service import FakeDialog, FakeClient, FakeFloodWait
    async def scenario():
        a, b = FakeDialog(-10001, 'A', 2), FakeDialog(-10002, 'B', 5)
        client = FakeClient([a,b])
        async def fail(entity, max_id=None):
            client.calls.append((entity,max_id))
            raise TimeoutError('network')
        client.send_read_acknowledge = fail
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        worker.smart_connect = SmartConnector(FakeCache())
        worker.smart_connect.mode = 'auto'
        worker.smart_connect.authorized = True
        worker.smart_connect.active = P1
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        monkeypatch.setitem(sys.modules,'telethon',telethon)
        monkeypatch.setitem(sys.modules,'telethon.errors',errors)
        result = await worker._op_mark_read(['-10001','-10002'])
        assert worker.smart_connect.needs_switch
        assert client.calls == [(a.entity,0)]
        assert result['pending'] == 1 and result['processed'] == 0
        assert result['outcomes']['-10002'] == 'pending'
    run(scenario())


@pytest.mark.parametrize('fail_rpc',[False,True])
def test_open_client_checks_real_rpc_contract_and_disconnects_on_error(monkeypatch, fail_rpc):
    import sys
    import types
    from cleaner.smart_connect import open_client
    calls=[]
    class GetConfig: pass
    class Client:
        async def connect(self): calls.append('connect')
        async def __call__(self, request):
            assert isinstance(request, GetConfig)
            calls.append('get_config')
            if fail_rpc: raise TimeoutError('RPC timed out')
        async def get_me(self):
            calls.append('get_me')
            return object()
        async def disconnect(self): calls.append('disconnect')
    client=Client()
    telegram=types.ModuleType('telethon')
    telegram.TelegramClient=lambda *a,**k:client
    telegram.functions=SimpleNamespace(help=SimpleNamespace(GetConfigRequest=GetConfig))
    sessions=types.ModuleType('telethon.sessions')
    sessions.StringSession=lambda value:value
    monkeypatch.setitem(sys.modules,'telethon',telegram)
    monkeypatch.setitem(sys.modules,'telethon.sessions',sessions)
    async def scenario():
        if fail_rpc:
            with pytest.raises(TimeoutError): await open_client(None,123,SECRET,'',probe=True)
            assert calls==['connect','get_config','disconnect']
        else:
            result,user=await open_client(None,123,SECRET,'',probe=True)
            assert result is client and user is None
            assert calls==['connect','get_config']
            await result.disconnect()
    run(scenario())


def test_first_response_cancels_parallel_probes_and_uses_saved_session_once():
    async def case():
        endpoints=[replace(P1,port=10000+n) for n in range(20)]
        winner=endpoints[3]
        live=0; peak=0; probes=[]; cancelled=[]; clients=[]; real=[]
        started=asyncio.Event()
        async def opener(p,api_id,api_hash,session,*,probe):
            nonlocal live,peak
            if not probe:
                assert live==0 and all(c.disconnected for c in clients)
                assert session=='existing-auth' and p==winner
                real.append(p)
                return FakeClient(session),SimpleNamespace(first_name='Test')
            assert session=='' and p is not None
            probes.append(p); live+=1;peak=max(peak,live)
            if len(probes)==AUTO_PARALLELISM:started.set()
            try:
                await started.wait()
                if p!=winner:await asyncio.sleep(10)
                c=FakeClient();clients.append(c);return c,None
            except asyncio.CancelledError:
                cancelled.append(p);raise
            finally:live-=1
        manager=SmartConnector(FakeCache(),opener=opener,resolver=resolved,
            bootstrap=lambda:endpoints,fetcher=lambda *_:pytest.fail('No downloads after a local success'))
        result=await asyncio.wait_for(manager.connect(AUTO,123,SECRET,'existing-auth'),2)
        assert result.endpoint==winner and result.user.first_name=='Test' and not result.client.disconnected
        assert peak==AUTO_PARALLELISM and probes==endpoints[:AUTO_PARALLELISM]
        assert set(cancelled)==set(probes)-{winner} and real==[winner]
        assert manager.cache_store.value.last==winner
        await result.client.disconnect()
    run(case())


def test_failed_handoff_resumes_cancelled_candidates_without_shared_auth():
    async def case():
        endpoints=[replace(P1,port=11000+n) for n in range(12)]
        first,second=endpoints[:2]
        clients=[]; real=[]; first_done=asyncio.Event(); attempts={}
        async def opener(p,api_id,api_hash,session,*,probe):
            if not probe:
                assert session=='saved' and all(c.disconnected for c in clients)
                real.append(p)
                if p==first:
                    first_done.set();raise TimeoutError()
                assert p==second
                return FakeClient(session),SimpleNamespace(first_name='Test')
            assert not session
            attempts[p]=attempts.get(p,0)+1
            if p==first or p==second and first_done.is_set():
                c=FakeClient();clients.append(c);return c,None
            await asyncio.sleep(10)
        manager=SmartConnector(FakeCache(),opener=opener,resolver=resolved,
            bootstrap=lambda:endpoints,fetcher=lambda *_:[])
        result=await asyncio.wait_for(manager.connect(AUTO,123,SECRET,'saved'),2)
        assert result.endpoint==second and real==[first,second]
        assert attempts[second]==2 and all(c.disconnected for c in clients)
        await result.client.disconnect()
    run(case())


def test_stop_cancels_live_search_and_waits_for_cleanup():
    async def case():
        import threading
        stop=threading.Event(); started=[]; finished=[]
        endpoints=[replace(P1,port=12000+n) for n in range(40)]
        async def opener(p,*args,**kwargs):
            started.append(p)
            if len(started)==AUTO_PARALLELISM:stop.set()
            try:await asyncio.sleep(20)
            finally:finished.append(p)
        cache=FakeCache();manager=SmartConnector(cache,opener=opener,resolver=resolved,
            bootstrap=lambda:endpoints,fetcher=lambda *_:[])
        with pytest.raises(SmartConnectionError,match='Connection stopped'):
            await asyncio.wait_for(manager.connect(AUTO,123,SECRET,'saved',stopped=stop.is_set),2)
        assert set(started)==set(finished) and len(started)==AUTO_PARALLELISM
        assert cache.value.last is None and manager.active is None
    run(case())


def test_stop_during_winner_cleanup_closes_temporary_client():
    async def case():
        import threading
        stop=threading.Event(); clients=[]; auth=[]
        class SlowClose(FakeClient):
            async def disconnect(self):
                stop.set();await asyncio.sleep(.2);self.disconnected=True
        async def opener(p,api_id,api_hash,session,*,probe):
            if not probe:auth.append(p);pytest.fail('Cancelled search must not start authenticated connection')
            c=SlowClose();clients.append(c);return c,None
        m=SmartConnector(FakeCache(),opener=opener,resolver=resolved,bootstrap=lambda:[P1,P2],fetcher=lambda *_:[])
        with pytest.raises(SmartConnectionError,match='Connection stopped'):
            await asyncio.wait_for(m.connect(AUTO,123,SECRET,'saved',stopped=stop.is_set),2)
        assert len(clients)==2 and all(c.disconnected for c in clients) and not auth
    run(case())


def test_progress_counts_real_candidates_and_source_updates():
    endpoints=[replace(P1,port=13000+n) for n in range(13)]
    reports=[]; called=[]
    async def opener(p,api_id,api_hash,session,*,probe):
        called.append((p,probe))
        if p!=endpoints[-1]:raise TimeoutError()
        return FakeClient(session),None if probe else SimpleNamespace(first_name='Test')
    m=SmartConnector(FakeCache(),opener=opener,resolver=resolved,bootstrap=lambda:endpoints[:3],
        fetcher=lambda *_:endpoints,report=reports.append)
    result=run(m.connect(AUTO,123,SECRET,'saved'))
    assert result.endpoint==endpoints[-1] and result.attempts==len(endpoints)
    assert any('из 13' in text for text in reports)
    assert len({p for p,probe in called if probe})==13
    assert [p for p,probe in called if not probe]==[endpoints[-1]]
