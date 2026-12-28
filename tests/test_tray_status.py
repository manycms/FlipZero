"""Tray state regressions: fake Telegram / fake native tray, real PNGs and Tk."""
from __future__ import annotations

import asyncio
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cleaner import service
from cleaner.config import Settings
from cleaner.service import TelegramWorker, TelegramAuthorizationRequired
from cleaner.tray import TrayController, STATES, load_status_images, tray_title
from cleaner.ui import CleanerUI, PALETTES

ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / 'assets' / 'FlipZero-256.png'


def states(worker):
    return [(e['state'], e.get('detail', '')) for e in worker.events.queue
            if e['kind'] == 'connection_state']


def worker_for(*, mode='direct'):
    worker = TelegramWorker.__new__(TelegramWorker)
    worker.events = queue.Queue()
    worker._connection_lock = asyncio.Lock()
    worker._cooldown_until = 0
    worker._tray_snapshot_ready = False
    worker._connection_state = ('disconnected', '')
    worker.smart_connect = SimpleNamespace(mode=mode, authorized=True, needs_switch=False, mark_failed=Mock())
    worker.secrets = SimpleNamespace(save_session=Mock())
    worker.client = SimpleNamespace(get_me=AsyncMock(return_value=object()), is_connected=lambda: True,
                                    disconnect=AsyncMock())
    return worker


def test_assets_have_distinct_colors_and_visible_alpha_at_native_size():
    from PIL import Image
    images = load_status_images(IMAGE)
    assert tuple(images) == STATES
    assert len({im.tobytes() for im in images.values()}) == 4
    for state, image in images.items():
        assert image.mode == 'RGBA' and image.size == (128, 128)
        assert image.getpixel((0, 0))[3] == 0
        small = image.resize((16, 16), Image.Resampling.LANCZOS)
        assert small.getchannel('A').getextrema() == (0, 255)
        # The check occupies the lower right; look for its saturated color.
        pixels = [small.getpixel((x, y)) for x in range(8, 15) for y in range(8, 14)]
        if state == 'connected': assert any(g > r+30 and g > b+30 and a > 160 for r,g,b,a in pixels)
        if state == 'connecting': assert any(r > 160 and g > 120 and b < 100 and a > 160 for r,g,b,a in pixels)
        if state == 'error': assert any(r > g+50 and r > b+50 and a > 160 for r,g,b,a in pixels)
        if state == 'disconnected': assert any(max(r,g,b)-min(r,g,b)<35 and a>160 for r,g,b,a in pixels)


def test_title_is_bilingual_and_does_not_expose_raw_details():
    assert 'Авто: выкл' in tray_title('connected')
    assert 'Auto: on' in tray_title('connected', language='en', automation=True)
    assert 'Пролистывание' in tray_title('connected', activity='mark_read')
    assert 'Пауза Telegram' in tray_title('connected', paused=True)
    assert 'Reconnecting' in tray_title('connecting', 'reconnecting', 'en')
    assert 'TEST_SECRET' not in tray_title('error', 'TEST_SECRET')
    assert len(tray_title('connected', paused=True, automation=True)) < 128


class FakeIcon:
    def __init__(self, name, icon, title, menu):
        self.name = name
        self._icon = icon
        self._title = title
        self.menu = menu
        self.visible = False
        self.updates = 0
        self.end = threading.Event()
    @property
    def icon(self): return self._icon
    @icon.setter
    def icon(self, value):
        self._icon = value
        self.updates += 1
    @property
    def title(self): return self._title
    @title.setter
    def title(self, value): self._title = value
    def run(self, setup):
        setup(self)
        assert self.end.wait(10)
    def stop(self): self.end.set()


def install_fake_tray(monkeypatch, factory=FakeIcon):
    class Menu(tuple):
        SEPARATOR = object()
        def __new__(cls, *args): return tuple.__new__(cls, args)
    monkeypatch.setitem(sys.modules, 'pystray', SimpleNamespace(
        Menu=Menu, MenuItem=lambda *a, **k: (a, k), Icon=factory))


def test_tray_updates_one_icon_without_restarting(monkeypatch):
    install_fake_tray(monkeypatch)
    events = queue.Queue()
    tray = TrayController(events)
    try:
        tray.set_status('connecting', language='en')
        assert tray.start(IMAGE, 'en')
        assert events.get(timeout=2)[0] == 'tray_ready'
        native = tray.icon
        assert native.icon is tray._images['connecting']
        assert 'Connecting' in native.title
        for state in ('error', 'connecting', 'connected', 'disconnected'):
            tray.set_status(state)
            assert native.icon is tray._images[state]
            assert tray.start(IMAGE)
            assert tray.icon is native
        tray.set_status('disconnected')
        assert native.updates == 4
        tray.set_status('connected', activity='mark_read', automation=True)
        assert 'Пролистывание' in native.title
        tray.set_status('connected', automation=False)
        assert 'Авто: выкл' in native.title
        assert native.updates == 5
    finally:
        tray.stop()
    assert tray.icon is None and not tray.thread


def test_tray_asset_missing_fails_closed(monkeypatch, tmp_path):
    install_fake_tray(monkeypatch)
    events = queue.Queue()
    tray = TrayController(events)
    assert not tray.start(tmp_path / 'base.png')
    assert events.get_nowait()[0] == 'tray_error'
    assert tray.icon is None


def test_tray_native_update_error_is_reported_once(monkeypatch):
    class BrokenIcon(FakeIcon):
        @FakeIcon.icon.setter
        def icon(self, value): raise OSError('native update failed')
    install_fake_tray(monkeypatch, BrokenIcon)
    tray = TrayController(queue.Queue())
    try:
        assert tray.start(IMAGE)
        assert tray.events.get(timeout=2)[0] == 'tray_ready'
        tray.set_status('connected')
        tray.set_status('error')
        assert tray.events.get_nowait()[0] == 'tray_error'
        assert tray.events.empty()
    finally: tray.stop()


def test_signin_initial_snapshot_and_logout_transitions():
    async def case():
        w = worker_for()
        w._op_connect = AsyncMock(return_value={'authorized': True})
        w._op_list_dialogs = AsyncMock(return_value={'dialogs': []})
        w._op_logout = AsyncMock(return_value={'ok': True})
        await w._dispatch('connect', 123, 'test', None)
        assert states(w) == [('connecting', ''), ('connecting', 'initial_sync')]
        # A heartbeat after authentication alone is not proof of working chats.
        await w._probe_tray_health()
        assert states(w)[-1] == ('connecting', 'initial_sync')
        await w._dispatch('list_dialogs')
        assert states(w)[-1] == ('connected', '')
        await w._dispatch('logout')
        assert states(w)[-1] == ('disconnected', '')
    asyncio.run(case())


@pytest.mark.parametrize('operation,result', [('connect', {'authorized':False}),
    ('request_code', {'sent':True}), ('sign_in_code', {'need_password':True}),
    ('qr_login', {'expired':True})])
def test_waiting_for_user_is_gray_not_yellow(operation, result):
    async def case():
        w = worker_for()
        setattr(w, '_op_'+operation, AsyncMock(return_value=result))
        await w._dispatch(operation)
        assert states(w)[-1] == ('disconnected', 'auth_required')
    asyncio.run(case())


def test_explicit_stop_is_gray_and_failed_connect_is_red():
    async def case():
        w = worker_for()
        w._op_connect = AsyncMock(side_effect=TimeoutError())
        stop = threading.Event()
        with pytest.raises(TimeoutError): await w._dispatch('connect', 123, 'test', stop)
        assert states(w)[-1] == ('error', 'connect_failed')
        stop.set()
        with pytest.raises(TimeoutError): await w._dispatch('connect', 123, 'test', stop)
        assert states(w)[-1] == ('disconnected', 'cancelled')
    asyncio.run(case())


@pytest.mark.parametrize('mode', ['direct', 'mtproto', 'auto'])
def test_hidden_idle_connection_loss_and_probe_recovery(monkeypatch, mode):
    monkeypatch.setattr(service, 'TRAY_HEALTH_TIMEOUT', .02)
    async def case():
        w = worker_for(mode=mode)
        w._tray_snapshot_ready = True
        w._connection_state = ('connected', '')
        async def stall(): await asyncio.Event().wait()
        w.client.get_me = stall
        await w._probe_tray_health()
        assert states(w)[-1] == ('error', 'network')
        assert not w._connection_lock.locked()
        assert w.smart_connect.mark_failed.called == (mode == 'auto')
        w.client.get_me = AsyncMock(return_value=object())
        if mode == 'auto':
            w.smart_connect.needs_switch = True
            await w._probe_tray_health()
            assert states(w)[-1] == ('error', 'reconnect_required')
            w.client.get_me.assert_not_awaited()
            w.smart_connect.needs_switch = False
        await w._probe_tray_health()
        assert states(w)[-1] == ('connected', '')
    asyncio.run(case())


def test_failed_initial_snapshot_cannot_turn_green_from_idle_ping():
    async def case():
        w = worker_for()
        w._op_list_dialogs = AsyncMock(side_effect=TimeoutError())
        with pytest.raises(TimeoutError): await w._dispatch('list_dialogs')
        assert states(w)[-1] == ('error', 'network')
        await w._probe_tray_health()
        assert states(w)[-1] == ('error', 'network')
        w._op_list_dialogs = AsyncMock(return_value={'dialogs':[]})
        await w._dispatch('list_dialogs')
        assert states(w)[-1] == ('connected', '')
    asyncio.run(case())


def test_foreground_operation_preempts_idle_heartbeat():
    async def case():
        w = worker_for()
        started = asyncio.Event()
        cancelled = asyncio.Event()
        async def stall():
            started.set()
            try: await asyncio.Event().wait()
            finally: cancelled.set()
        w.client.get_me = stall
        health = asyncio.create_task(w._probe_tray_health())
        await started.wait()
        w._op_list_dialogs = AsyncMock(return_value={'dialogs': []})
        await asyncio.wait_for(w._dispatch('list_dialogs'), 2)
        with pytest.raises(asyncio.CancelledError): await health
        assert cancelled.is_set()
        assert states(w)[-1] == ('connected', '')
    asyncio.run(case())


def test_no_probe_during_cooldown_or_existing_operation():
    async def case():
        w = worker_for()
        async with w._connection_lock:
            await w._probe_tray_health()
        w._cooldown_until = time.monotonic() + 120
        await w._probe_tray_health()
        w.client.get_me.assert_not_awaited()
        assert not states(w)
    asyncio.run(case())


def test_expired_session_is_red_but_independent_probe_failure_does_not_change_account():
    async def case():
        w = worker_for()
        w._tray_snapshot_ready = True
        w._connection_state = ('connected', '')
        w._op_test_connection = AsyncMock(side_effect=TimeoutError())
        with pytest.raises(TimeoutError): await w._dispatch('test_connection')
        assert not states(w)
        w.client.get_me.return_value = None
        await w._probe_tray_health()
        assert states(w)[-1] == ('error', 'auth_lost')
    asyncio.run(case())


def test_partial_write_failure_does_not_turn_green_after_reconnect():
    async def case():
        w = worker_for()
        w._set_connection_state('connecting', 'reconnecting')
        w._proxy_network_failed(TimeoutError())
        w._report_operation_success('mark_read', {'pending': 1})
        assert states(w)[-1] == ('error', 'network')
    asyncio.run(case())


def test_withdrawn_tk_updates_tray_and_idle_probe_without_auto_mark(monkeypatch):
    import tkinter as tk
    try: root = tk.Tk()
    except tk.TclError as exc: pytest.skip(str(exc))
    try:
        root.withdraw()
        app = CleanerUI.__new__(CleanerUI)
        app.root, app.p = root, PALETTES['light']
        app.settings = Settings(auto_enabled=False)
        app.authorized, app.busy = True, ''
        app._tray_hidden = True
        app._closed = False
        app._dialog_sync_state = 'ready'
        app.tray = SimpleNamespace(set_status=Mock())
        app.worker = SimpleNamespace(request_connection_health=Mock())
        app._next_tray_health = 0
        app._maybe_check_tray_health()
        app.worker.request_connection_health.assert_called_once()
        app._maybe_check_tray_health()
        app.worker.request_connection_health.assert_called_once()
        app.events = queue.Queue()
        app.tray_events = queue.Queue()
        app.pulse = SimpleNamespace(heartbeat_if_due=lambda:None)
        app._poll_update_events = lambda:None
        app._update_auto_status = lambda:None
        app._next_unread_refresh = float('inf')
        app._unread_refresh_busy = False
        app.footer_connection_var = tk.StringVar(root)
        app.footer_connection_label = tk.Label(root)
        for state, detail in [('connecting','reconnecting'), ('error','network'), ('connected','')]:
            app.events.put({'kind':'connection_state','state':state,'detail':detail})
            app._poll()
            assert app.tray.set_status.call_args.args == (state,)
            assert app.tray.set_status.call_args.kwargs['detail'] == detail
            assert root.state() == 'withdrawn'
        assert 'подключён' in app.footer_connection_var.get()
        app.settings.language = 'en'
        app._sync_tray_status()
        assert app.tray.set_status.call_args.kwargs['language'] == 'en'
    finally:
        for callback in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(callback)
        root.destroy()


def test_flood_wait_keeps_known_good_connection_and_publishes_pause():
    async def case():
        w = worker_for()
        w._connection_state = ('connected', '')
        w._tray_snapshot_ready = True
        class FloodWaitError(Exception):
            seconds = 12
        w.client.get_me = AsyncMock(side_effect=FloodWaitError())
        await w._probe_tray_health()
        assert w._connection_state == ('connected', '')
        assert w._cooldown_remaining() > 0
        assert any(e['kind'] == 'connection_cooldown' for e in w.events.queue)
        w.smart_connect.mark_failed.assert_not_called()
    asyncio.run(case())


def test_authorization_loss_during_normal_operation_has_distinct_status():
    async def case():
        w = worker_for()
        w._connection_state = ('connected', '')
        w._tray_snapshot_ready = True
        w._op_list_dialogs = AsyncMock(side_effect=TelegramAuthorizationRequired('sign in again'))
        with pytest.raises(TelegramAuthorizationRequired): await w._dispatch('list_dialogs')
        assert states(w)[-1] == ('error', 'auth_lost')
        assert not w._tray_snapshot_ready
    asyncio.run(case())
