"""Runtime regression: a successful sign-in is not proof of working dialog RPCs.

All peers, sessions and sockets in these tests are synthetic. No live Telegram.
"""
from __future__ import annotations

import asyncio
import queue
import time
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest
from cleaner import service
from cleaner.service import TelegramWorker
from cleaner.smart_connect import SmartConnector, ProxyCache, SmartConnectionError, ConnectOptions
from tests.test_smart_connect import FakeCache, FakeClient, P1, P2, SECRET, AUTO, resolved
from tests.test_service import FakeDialog


class DialogClient(FakeClient):
    def __init__(self, rows=(), *, stall=False, auth_stall=False):
        super().__init__('existing-session')
        self.rows = list(rows)
        self.stall = stall
        self.auth_stall = auth_stall
        self.cancelled = False
        self.calls = 0

    async def is_user_authorized(self):
        if self.auth_stall:
            await asyncio.Event().wait()
        return True

    async def iter_dialogs(self, limit=None):
        self.calls += 1
        for row in self.rows:
            yield row
        if self.stall:
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled = True


def make_worker(old, replacement=None, *, mode='auto'):
    worker = TelegramWorker.__new__(TelegramWorker)
    worker.client = old
    worker.dialogs = {'-10099': FakeDialog(-10099, 'previous snapshot', 7)}
    worker.events = queue.Queue()
    worker._connection_lock = asyncio.Lock()
    worker._connection_credentials = (123, SECRET)
    worker._cooldown_until = 0
    worker.secrets = SimpleNamespace(load=lambda: {'session': 'existing-session'}, save_session=Mock())
    calls = []
    async def opener(p, api_id, api_hash, session, *, probe):
        assert p == P2, 'must not use a failed route or silently use direct mode'
        assert old.disconnected
        # Never connect the user's actual session in a parallel probe.
        assert session == ('' if probe else 'existing-session')
        calls.append(('probe' if probe else 'connect', p))
        return (FakeClient() if probe else replacement), SimpleNamespace(first_name='Test')
    manager = SmartConnector(FakeCache(ProxyCache(time.time(), [P1, P2], P1)),
                             opener=opener, resolver=resolved, bootstrap=lambda: [],
                             fetcher=lambda *_: [])
    manager.mode = mode
    manager.options = AUTO if mode == 'auto' else ConnectOptions()
    manager.authorized = True
    manager.active = P1
    worker.smart_connect = manager
    return worker, calls


def test_first_dialog_snapshot_recovers_from_stalled_proxy(monkeypatch):
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .025)
    async def case():
        old = DialogClient([FakeDialog(-10001, 'partial', 4)], stall=True)
        new = DialogClient([FakeDialog(-10002, 'new snapshot', 9)])
        worker, calls = make_worker(old, new)
        result = await asyncio.wait_for(worker._dispatch('list_dialogs'), 2)
        assert old.cancelled and old.disconnected
        assert worker.client is new and new.calls == 1
        assert calls == [('probe', P2), ('connect', P2)]
        assert set(worker.dialogs) == {'-10002'}
        assert result['dialogs'][0]['unread'] == 9
        assert worker.smart_connect.active == P2 and not worker.smart_connect.needs_switch
        tray_events = [(e['state'], e.get('detail', '')) for e in worker.events.queue
                       if e.get('kind') == 'connection_state']
        assert ('connecting', 'reconnecting') in tray_events
        assert tray_events[-1] == ('connected', '')
        assert not worker._connection_lock.locked()
        worker.secrets.save_session.assert_not_called()
    asyncio.run(case())


@pytest.mark.parametrize('auth_stall', [False, True])
@pytest.mark.parametrize('mode', ['direct', 'mtproto'])
def test_manual_route_stall_releases_queue_without_changing_snapshot(monkeypatch, mode, auth_stall):
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .025)
    async def case():
        client = DialogClient([FakeDialog(-10001, 'partial', 4)], stall=not auth_stall, auth_stall=auth_stall)
        worker, calls = make_worker(client, mode=mode)
        previous = worker.dialogs.copy()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker._dispatch('list_dialogs'), 1)
        assert worker.dialogs == previous and not worker._connection_lock.locked()
        assert calls == [] and not client.disconnected
        client.auth_stall = client.stall = False
        assert len((await worker._dispatch('list_dialogs'))['dialogs']) == 1
    asyncio.run(case())


def test_second_stalled_proxy_does_not_repeat_forever(monkeypatch):
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .025)
    async def case():
        old = DialogClient(stall=True)
        new = DialogClient(stall=True)
        worker, calls = make_worker(old, new)
        previous = worker.dialogs.copy()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker._dispatch('list_dialogs'), 2)
        assert calls == [('probe', P2), ('connect', P2)]
        assert old.cancelled and new.cancelled
        assert worker.smart_connect.needs_switch
        assert set(worker.smart_connect.bad) == {P1, P2}
        assert worker.dialogs == previous and not worker._connection_lock.locked()
    asyncio.run(case())


def test_background_poll_does_not_start_long_proxy_search(monkeypatch):
    monkeypatch.setattr(service, 'BACKGROUND_COUNTS_TIMEOUT', .025)
    async def case():
        old = DialogClient()
        worker, calls = make_worker(old, DialogClient())
        async def stalled(ids):
            await asyncio.Event().wait()
        worker._op_refresh_unread_counts = stalled
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker._dispatch('refresh_unread_counts', ['-10099']), 1)
        assert worker.smart_connect.needs_switch and not worker._connection_lock.locked()
        with pytest.raises(SmartConnectionError, match='Reconnect required'):
            await worker._dispatch('refresh_unread_counts', ['-10099'])
        assert calls == [] and not old.disconnected
        await worker._dispatch('list_dialogs')
        assert calls == [('probe', P2), ('connect', P2)]
    asyncio.run(case())


def test_slow_pagination_is_allowed_while_making_progress(monkeypatch):
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .10)
    monkeypatch.setattr(service, 'DIALOGS_TOTAL_TIMEOUT', 2)
    async def case():
        class Paginated(DialogClient):
            async def iter_dialogs(self, limit=None):
                for i in range(201):
                    if i % 100 == 0:
                        await asyncio.sleep(.06)
                    yield FakeDialog(-10000-i, f'row {i}', 1)
        worker, _ = make_worker(Paginated(), mode='direct')
        result = await worker._dispatch('list_dialogs')
        assert len(result['dialogs']) == 201
        reports = [event for event in worker.events.queue if event.get('kind') == 'connection_status']
        assert len(reports) == 2 and '200' in reports[-1]['message']
    asyncio.run(case())


def test_dialog_total_budget_limits_continuously_slow_server(monkeypatch):
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .1)
    monkeypatch.setattr(service, 'DIALOGS_TOTAL_TIMEOUT', .12)
    async def case():
        class Endless(DialogClient):
            async def iter_dialogs(self, limit=None):
                while True:
                    await asyncio.sleep(.03)
                    yield FakeDialog(-10001, 'slow', 2)
        worker, _ = make_worker(Endless(), mode='direct')
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker._dispatch('list_dialogs'), 1)
        assert set(worker.dialogs) == {'-10099'}
    asyncio.run(case())


@pytest.mark.parametrize('mode', ['auto', 'direct', 'mtproto'])
def test_real_waiting_write_is_not_replayed_or_followed_by_more_writes(monkeypatch, mode):
    import sys
    import types
    from tests.test_service import FakeClient as MarkClient, FakeFloodWait
    monkeypatch.setattr(service, 'RPC_TIMEOUT', .025)
    async def case():
        a, b = FakeDialog(-10001, 'A', 2), FakeDialog(-10002, 'B', 5)
        client = MarkClient([a, b])
        async def stall(entity, max_id=None):
            client.calls.append((entity, max_id))
            await asyncio.Event().wait()
        client.send_read_acknowledge = stall
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        worker.smart_connect = SmartConnector(FakeCache())
        worker.smart_connect.mode = mode
        worker.smart_connect.authorized = True
        worker.smart_connect.active = P1
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        monkeypatch.setitem(sys.modules, 'telethon', telethon)
        monkeypatch.setitem(sys.modules, 'telethon.errors', errors)
        result = await asyncio.wait_for(worker._op_mark_read(['-10001', '-10002']), 1)
        assert worker.smart_connect.needs_switch == (mode == 'auto')
        assert client.calls == [(a.entity, 0)]
        assert result['pending'] == 1 and result['processed'] == 0
        assert result['outcomes']['-10002'] == 'pending'
    asyncio.run(case())


def test_ui_does_not_claim_zero_before_dialog_snapshot():
    import tkinter as tk
    from cleaner.ui import CleanerUI, PALETTES
    from cleaner.config import Settings
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        app = CleanerUI.__new__(CleanerUI)
        app.root, app.p = root, PALETTES['light']
        app.settings = Settings()
        app.authorized, app.busy = True, ''
        app.dialogs, app.last_result = [], None
        app.metric_vars = [tk.StringVar(root) for _ in range(4)]
        app.hero_metric_var = tk.StringVar(root)
        app.counter_var = tk.StringVar(root)
        app.footer_connection_var = tk.StringVar(root)
        app.footer_connection_label = tk.Label(root)
        app.hero_button = tk.Button(root)
        app._set_dialog_sync_state('loading')
        assert app.metric_vars[0].get() == app.hero_metric_var.get() == '…'
        assert 'загрузка списка' in app.footer_connection_var.get()
        assert app.hero_button.cget('state') == 'disabled'
        app._set_dialog_sync_state('error')
        assert app.hero_metric_var.get() == '?'
        assert 'список не обновлён' in app.footer_connection_var.get()
        assert app.hero_button.cget('state') == 'disabled'
        app._set_dialog_sync_state('ready')
        assert app.hero_metric_var.get() == '0'
        assert 'подключён' in app.footer_connection_var.get()
        assert app.hero_button.cget('state') == 'normal'
    finally:
        root.destroy()
