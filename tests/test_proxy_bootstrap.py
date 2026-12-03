"""First-run Smart Connect must not require a VPN or an online proxy list."""
from __future__ import annotations

import asyncio
import ipaddress
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cleaner.smart_connect import (
    CacheStore, ConnectionStore, ConnectOptions, ProxyCache, ProxyConfigError,
    SmartConnector, SmartConnectionError, bootstrap_candidates, AUTO_PARALLELISM,
)
from cleaner.ui import CleanerUI, PALETTES
from cleaner.smart_connect_ui import ConnectionDialog
from tests.test_smart_connect import FakeCache, FakeClient, P1, P2, SECRET, AUTO, resolved


def run(coro):
    return asyncio.run(coro)


def test_bundled_list_uses_only_valid_unique_candidates():
    endpoints = bootstrap_candidates()
    assert len(endpoints) >= 30
    assert len(set(endpoints)) == len(endpoints)
    assert {p.kind for p in endpoints} == {'classic', 'dd', 'ee'}
    assert all(ipaddress.ip_address(p.host).is_global and p.port == 443 for p in endpoints if p.kind in ('classic','dd'))


def test_empty_cache_bootstraps_without_any_https_feed_or_direct_connection():
    calls=[]
    async def open_(p, api_id, api_hash, session, *, probe):
        calls.append((p,session))
        return FakeClient(session), SimpleNamespace(first_name='Test')
    cache=FakeCache()
    manager=SmartConnector(cache, opener=open_, resolver=resolved,
                           bootstrap=lambda:[P1,P2],
                           fetcher=lambda *_:pytest.fail('No HTTPS request is needed'))
    result=run(manager.connect(AUTO,123,SECRET,'saved-session'))
    assert calls==[(P1,''),(P2,''),(P1,'saved-session')]
    assert result.endpoint==P1 and cache.value.last==P1
    assert cache.value.endpoints==[P1,P2]


def test_unreachable_feeds_do_not_prevent_later_local_candidate():
    async def scenario():
        candidates=[replace(P1,port=10000+n) for n in range(AUTO_PARALLELISM+5)]
        called=[]; fetched=[]
        loop=asyncio.get_running_loop()
        failed_sources=asyncio.Event()
        async def open_(p,*args,**kwargs):
            called.append(p)
            if p!=candidates[-1]:
                raise TimeoutError()
            # This scenario explicitly exercises *all* failed feeds before a
            # later local success. Without this ordering the correct early
            # winner can cancel the downloader after only one/two sources.
            await asyncio.wait_for(failed_sources.wait(),timeout=5)
            return FakeClient(), SimpleNamespace(first_name='Test')
        def fetch(path):
            fetched.append(path)
            if len(fetched)==len(AUTO.sources):
                loop.call_soon_threadsafe(failed_sources.set)
            raise OSError('HTTPS unavailable')
        manager=SmartConnector(FakeCache(),opener=open_,resolver=resolved,fetcher=fetch,
                               bootstrap=lambda:candidates)
        assert (await manager.connect(AUTO,123,SECRET,'session')).endpoint==candidates[-1]
        assert called==candidates+[candidates[-1]] and None not in called
        assert fetched==list(AUTO.sources)
    run(scenario())


def test_auto_without_consent_does_not_load_bootstrap_or_open_sockets():
    def forbidden(*_args,**_kwargs):
        pytest.fail('must require explicit consent')
    manager=SmartConnector(FakeCache(),opener=forbidden,fetcher=forbidden,bootstrap=forbidden)
    with pytest.raises(ProxyConfigError):
        run(manager.connect(ConnectOptions('auto'),123,SECRET,''))


def test_offline_failures_are_bounded_and_do_not_try_direct():
    candidates=[replace(P1,port=10000+n) for n in range(25)]
    seen=[]
    async def open_(p,*args,**kwargs):
        seen.append(p)
        raise TimeoutError()
    manager=SmartConnector(FakeCache(),opener=open_,resolver=resolved,fetcher=lambda *_:[],bootstrap=lambda:candidates)
    with pytest.raises(SmartConnectionError,match='No working proxy found'):
        run(manager.connect(AUTO,123,SECRET,''))
    assert seen==candidates
    assert None not in seen


def test_import_from_txt_prioritises_valid_candidates_and_preserves_old_list(tmp_path):
    store=CacheStore(tmp_path/'cache.dpapi',crypt=lambda d,e:d[::-1])
    store.save(ProxyCache(1,[P1],P1))
    source=tmp_path/'list.txt'
    source.write_text(P2.link()+'\n'+P2.link()+'\n'+replace(P1,host='127.0.0.1').link(),encoding='utf-8-sig')
    assert store.import_file(source)==1
    result=store.load()
    assert result.endpoints==[P2,P1] and result.last is None
    assert result.updated>1
    before=store.path.read_bytes()
    source.write_text('invalid',encoding='utf-8')
    with pytest.raises(ProxyConfigError): store.import_file(source)
    assert store.path.read_bytes()==before


def test_settings_can_be_configured_before_any_api_credentials(tmp_path,monkeypatch):
    import tkinter as tk
    try: root=tk.Tk()
    except tk.TclError as exc: pytest.skip(str(exc))
    try:
        store=ConnectionStore(tmp_path/'connection.dpapi',crypt=lambda d,e:d[::-1])
        monkeypatch.setattr('cleaner.smart_connect_ui.ConnectionStore',lambda:store)
        app=CleanerUI.__new__(CleanerUI)
        app.root=root;app.p=PALETTES['light'];app.t=lambda ru,en:ru;app.busy=''
        app.worker=SimpleNamespace(smart_connect=SimpleNamespace(label=''))
        app.api_id_var=tk.StringVar(root);app.api_hash_var=tk.StringVar(root)
        app._start=Mock();app._connect=Mock();app._set_status=Mock()
        dialog=ConnectionDialog(app)
        assert dialog.mode.get()=='auto' and not dialog.consent.get()
        dialog.consent.set(True);dialog.save()
        assert dialog.closed and store.load()==AUTO and store.configured()
        app._connect.assert_not_called();app._start.assert_not_called()
    finally: root.destroy()


def test_settings_open_and_save_while_direct_connection_is_busy(tmp_path,monkeypatch):
    import tkinter as tk
    try: root=tk.Tk()
    except tk.TclError as exc: pytest.skip(str(exc))
    try:
        store=ConnectionStore(tmp_path/'connection.dpapi',crypt=lambda d,e:d[::-1])
        monkeypatch.setattr('cleaner.smart_connect_ui.ConnectionStore',lambda:store)
        app=CleanerUI.__new__(CleanerUI)
        app.root=root;app.p=PALETTES['light'];app.t=lambda ru,en:ru;app.busy='connect'
        app.worker=SimpleNamespace(smart_connect=SimpleNamespace(label=''))
        app.api_id_var=tk.StringVar(root,value='123');app.api_hash_var=tk.StringVar(root,value=SECRET)
        import threading
        app._connection_stop=threading.Event()
        app._start=Mock();app._connect=Mock(return_value=True);app._set_status=Mock();app._clear_busy=Mock()
        app._open_connection_settings()
        dialog=app.connection_dialog
        dialog.mode.set('mtproto');dialog.link.set(P1.link());dialog.save()
        assert not dialog.closed and dialog.connecting and app._connection_retry_pending and app._connection_stop.is_set()
        app._connect.assert_not_called()
        assert store.load().link==P1.link()
        assert app._retry_saved_connection()
        app._clear_busy.assert_called_once();app._connect.assert_called_once()
        assert not app._retry_saved_connection()
        dialog.connection_finished();assert dialog.closed
    finally: root.destroy()


@pytest.mark.parametrize('configured',[True,False])
def test_first_start_with_saved_session_waits_for_explicit_route(tmp_path,monkeypatch,configured):
    store=ConnectionStore(tmp_path/'connection.dpapi',crypt=lambda d,e:d[::-1])
    if configured: store.save(ConnectOptions())
    monkeypatch.setattr('cleaner.ui.ConnectionStore',lambda:store)
    app=CleanerUI.__new__(CleanerUI)
    app.busy='';app.authorized=False
    app.secret_store=SimpleNamespace(load=lambda:{'session':'old-session','api_id':'123','api_hash':SECRET})
    app.api_id_var=Mock();app.api_hash_var=Mock();app._connect=Mock();app._open_connection_settings=Mock()
    app._autoconnect()
    app.api_id_var.set.assert_called_once_with('123')
    app.api_hash_var.set.assert_called_once_with(SECRET)
    assert app._connect.call_count==int(configured)
    assert app._open_connection_settings.call_count==int(not configured)


def test_click_connect_before_selecting_transport_opens_settings(tmp_path,monkeypatch):
    monkeypatch.setattr('cleaner.ui.ConnectionStore',lambda:ConnectionStore(tmp_path/'connection.dpapi'))
    app=CleanerUI.__new__(CleanerUI)
    app._open_connection_settings=Mock();app._start=Mock()
    app._connect()
    app._open_connection_settings.assert_called_once()
    app._start.assert_not_called()


def test_stale_nonempty_cache_can_use_bundled_candidate_when_feeds_are_down():
    cached=[replace(P1,port=10000+n) for n in range(20)]
    seen=[]
    async def open_(p,*args,**kwargs):
        seen.append(p)
        if p!=P2: raise TimeoutError()
        return FakeClient(), SimpleNamespace(first_name='Test')
    manager=SmartConnector(FakeCache(ProxyCache(1,cached)),opener=open_,resolver=resolved,
                           fetcher=lambda *_:[],bootstrap=lambda:[P2])
    result=run(manager.connect(AUTO,123,SECRET,'session'))
    assert result.endpoint==P2 and seen[:AUTO_PARALLELISM]==cached[:AUTO_PARALLELISM] and seen[-1]==P2
