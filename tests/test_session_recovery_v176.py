"""Terminal authorization errors and transport cleanup. No live Telegram calls."""
from __future__ import annotations

import asyncio
import queue
import sys
import threading
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cleaner import service, security
from cleaner.service import TelegramWorker, safe_error
from cleaner.smart_connect import (SmartConnector, ConnectOptions, ProxyCache,
                                   ConnectionCleanupError, SessionInvalidatedError,
                                   disconnect_client, session_invalidated)
from cleaner.ui import CleanerUI
from tests.test_smart_connect import FakeCache, FakeClient, P1, P2, AUTO, resolved, SECRET
from tests.test_service import FakeClient as MarkClient, FakeDialog, FakeFloodWait


class AuthKeyDuplicatedError(Exception):
    pass


class Store:
    def __init__(self):
        self.data = {'api_id': '123', 'api_hash': SECRET, 'session': 'old-key'}
        self.saved = []
        self.fail = False

    def load(self):
        return self.data.copy()

    def save_session(self, value):
        if self.fail:
            raise OSError('synthetic store failure')
        self.saved.append(value)
        self.data['session'] = value


def worker(manager, client=None):
    w = TelegramWorker.__new__(TelegramWorker)
    w.client = client
    w.smart_connect = manager
    w.secrets = Store()
    w.events = queue.Queue()
    w._connection_lock = asyncio.Lock()
    w._connection_credentials = (123, SECRET)
    w._cooldown_until = 0
    w._tray_snapshot_ready = True
    w._connection_state = ('connected', '')
    return w


def session_events(w):
    return [e for e in w.events.queue if e['kind'] == 'session_invalidated']


def direct_store(monkeypatch, options=None):
    monkeypatch.setattr(service, 'ConnectionStore', lambda: SimpleNamespace(load=lambda: options or ConnectOptions()))


def test_duplicate_on_start_stops_proxy_rotation_and_next_click_uses_empty_key(monkeypatch):
    direct_store(monkeypatch, AUTO)
    async def case():
        used = []
        async def open_(p, api_id, api_hash, session, *, probe):
            used.append((p, session, probe))
            if session:
                raise AuthKeyDuplicatedError('synthetic secret must not appear in UI')
            return FakeClient('new-key'), None
        manager = SmartConnector(FakeCache(ProxyCache(time.time(), [P1,P2], P1)),
                                 opener=open_, resolver=resolved, bootstrap=lambda: [])
        w = worker(manager)
        with pytest.raises(AuthKeyDuplicatedError):
            await w._dispatch('connect',123,SECRET)
        assert used == [(P1,'old-key',False)]
        assert w.secrets.data == {'api_id':'123','api_hash':SECRET,'session':''}
        assert not manager.authorized and not manager.needs_switch
        assert session_events(w)[-1]['duplicated']
        assert w._connection_state == ('error','auth_lost')
        assert 'synthetic secret' not in safe_error(AuthKeyDuplicatedError('synthetic secret'))
        result = await w._dispatch('connect',123,SECRET)
        assert not result['authorized'] and used[-1] == (P1,'',False)
        assert w.secrets.saved == ['']  # A fresh unauthenticated key is not persisted.
        w._persist_session()
        assert w.secrets.data['session'] == 'new-key' and manager.authorized
    asyncio.run(case())


def test_saved_key_with_no_authorized_user_is_never_reused(monkeypatch):
    direct_store(monkeypatch)
    async def case():
        old = FakeClient('old-key')
        async def open_(*args, **kwargs):
            return old, None
        w = worker(SmartConnector(FakeCache(), opener=open_))
        with pytest.raises(SessionInvalidatedError):
            await w._dispatch('connect',123,SECRET)
        assert old.disconnected and w.client is None
        assert w.secrets.data['session'] == ''
    asyncio.run(case())


@pytest.mark.parametrize('operation', ['list_dialogs','refresh_unread_counts','fetch_avatars','inspect_dialog'])
def test_invalidated_session_during_account_rpc(operation):
    async def case():
        old = FakeClient('old-key')
        manager = SmartConnector(FakeCache())
        manager.authorized = True
        w = worker(manager, old)
        setattr(w,'_op_'+operation,AsyncMock(side_effect=AuthKeyDuplicatedError()))
        with pytest.raises(AuthKeyDuplicatedError):
            await w._dispatch(operation)
        assert old.disconnected and w.client is None and not manager.authorized
        assert w.secrets.saved == ['']
        assert session_events(w)[-1]['duplicated']
    asyncio.run(case())


def test_write_pass_aborts_on_first_duplicate(monkeypatch):
    async def case():
        a, b = FakeDialog(-10001,'A',7),FakeDialog(-10002,'B',9)
        old = MarkClient([a,b])
        old.disconnect = AsyncMock()
        old.is_connected = lambda: True
        async def ack(entity, **kwargs):
            old.calls.append(entity)
            raise AuthKeyDuplicatedError()
        old.send_read_acknowledge = ack
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        monkeypatch.setitem(sys.modules,'telethon',telethon)
        monkeypatch.setitem(sys.modules,'telethon.errors',errors)
        manager = SmartConnector(FakeCache()); manager.authorized = True
        w = worker(manager,old); w.dialogs = {}
        with pytest.raises(AuthKeyDuplicatedError):
            await w._dispatch('mark_read',['-10001','-10002'])
        assert old.calls == [a.entity]
        old.disconnect.assert_awaited_once()
        assert w.secrets.saved == [''] and not manager.authorized
    asyncio.run(case())


def test_heartbeat_cleanup_cannot_be_cancelled_by_foreground_operation(monkeypatch):
    direct_store(monkeypatch)
    async def case():
        started, allow = asyncio.Event(),asyncio.Event()
        old = FakeClient('old-key')
        old.get_me = AsyncMock(side_effect=AuthKeyDuplicatedError())
        async def close():
            started.set(); await allow.wait(); old.disconnected = True
        old.disconnect = close
        async def open_(*args, **kwargs):
            assert old.disconnected and args[3] == ''
            return FakeClient('new-key'),None
        manager = SmartConnector(FakeCache(),opener=open_); manager.authorized = True
        w = worker(manager,old)
        health = asyncio.create_task(w._probe_tray_health())
        await started.wait()
        connect = asyncio.create_task(w._dispatch('connect',123,SECRET))
        await asyncio.sleep(.01)
        assert not health.done() and not connect.done()
        allow.set()
        await asyncio.wait_for(asyncio.gather(health,connect),2)
        assert old.disconnected and w.secrets.saved == ['']
    asyncio.run(case())


def test_failed_clear_does_not_allow_stale_key_reuse(monkeypatch):
    direct_store(monkeypatch)
    async def case():
        opened = []
        async def open_(*args, **kwargs):
            opened.append(args[3]); return FakeClient('new-key'),None
        manager = SmartConnector(FakeCache(),opener=open_); manager.authorized = True
        old = FakeClient('old-key')
        w = worker(manager,old); w.secrets.fail = True
        w._op_list_dialogs = AsyncMock(side_effect=AuthKeyDuplicatedError())
        with pytest.raises(AuthKeyDuplicatedError): await w._dispatch('list_dialogs')
        assert session_events(w)[-1]['storage_error'] and w.secrets.data['session'] == 'old-key'
        with pytest.raises(SessionInvalidatedError): await w._dispatch('connect',123,SECRET)
        assert opened == []
        w.secrets.fail = False
        await w._dispatch('connect',123,SECRET)
        assert opened == [''] and not w._discard_session_pending
    asyncio.run(case())


def test_failed_disconnect_blocks_every_new_authenticated_attempt(monkeypatch):
    direct_store(monkeypatch)
    async def case():
        old = FakeClient('old-key'); old.disconnect = AsyncMock(side_effect=OSError())
        opener = AsyncMock()
        manager = SmartConnector(FakeCache(),opener=opener); manager.authorized = True
        w = worker(manager,old)
        for _ in range(2):
            with pytest.raises(ConnectionCleanupError): await w._dispatch('connect',123,SECRET)
        opener.assert_not_awaited()
        assert w._unsafe_transport and not manager.authorized and w.secrets.saved == []
        assert w._connection_state == ('error','restart_required')
        assert any(e['kind']=='session_blocked' for e in w.events.queue)
    asyncio.run(case())


def test_stop_waits_until_transport_closes():
    async def case():
        started, allow = asyncio.Event(),asyncio.Event()
        async def close():
            started.set(); await allow.wait()
        task = asyncio.create_task(disconnect_client(SimpleNamespace(disconnect=close)))
        await started.wait(); task.cancel(); await asyncio.sleep(.01)
        assert not task.done()
        allow.set()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(case())


def test_disposable_probe_auth_error_does_not_invalidate_saved_session():
    async def case():
        calls=[]
        async def open_(p,api_id,api_hash,session,*,probe):
            calls.append((p,session,probe))
            if p==P1 and probe: raise AuthKeyDuplicatedError()
            return FakeClient(session),None if probe else object()
        manager=SmartConnector(FakeCache(ProxyCache(time.time(),[P1,P2])),opener=open_,
                               resolver=resolved,bootstrap=lambda:[])
        await manager.connect(AUTO,123,SECRET,'old-key')
        assert [c for c in calls if not c[2]]==[(P2,'old-key',False)]
        assert manager.authorized
    asyncio.run(case())


def test_temporary_auth_key_not_found_is_not_erased():
    class AuthKeyNotFound(Exception): pass
    assert not session_invalidated(AuthKeyNotFound())


def test_credential_save_cannot_restore_an_invalidated_session(monkeypatch,tmp_path):
    monkeypatch.setattr(security,'_dpapi',lambda payload,encrypt:payload[::-1])
    store=security.SecretStore(tmp_path/'auth.dpapi')
    store.save({'api_id':'123','api_hash':'initial','session':'old-key'})
    loaded, allow=threading.Event(),threading.Event()
    original=store.load
    def load():
        result=original()
        if threading.current_thread().name=='credential-write':
            loaded.set(); assert allow.wait(2)
        return result
    monkeypatch.setattr(store,'load',load)
    first=threading.Thread(name='credential-write',target=lambda:store.save_credentials('456','new'))
    second=threading.Thread(target=lambda:store.save_session(''))
    first.start(); assert loaded.wait(2); second.start(); allow.set()
    first.join(2); second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert original()=={'api_id':'456','api_hash':'new','session':''}


def test_ui_session_loss_stops_automation_but_preserves_user_settings():
    app=CleanerUI.__new__(CleanerUI)
    app.authorized=True; app.account_name='Test'; app.login_stage=3
    app.auto_deadline=123; app._unread_refresh_generation=4; app.busy='list_dialogs'
    app.settings=SimpleNamespace(language='ru',auto_enabled=True,selected={'1'},protected={'2'})
    app.avatar_paths={}; app.avatar_requested=set(); app.last_chat_results={}; app.last_topic_results={}
    app._close_qr_dialog=Mock(); app._render=Mock(); app._set_status=Mock(); app._log=Mock()
    app._session_failure({'kind':'session_invalidated','duplicated':True})
    assert not app.authorized and app.auto_deadline is None and app.login_stage==0
    assert app.settings.auto_enabled and app.settings.selected=={'1'} and app.settings.protected=={'2'}
    assert app.busy=='list_dialogs' and app._unread_refresh_generation==5
    assert 'AuthKeyDuplicatedError' in app._set_status.call_args.args[0]
    app._render.assert_called_once()
