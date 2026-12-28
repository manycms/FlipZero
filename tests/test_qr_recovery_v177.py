"""QR outcomes and compact 2FA screen, without contacting Telegram."""
import asyncio
import queue
import sys
import tkinter as tk
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from cleaner.service import TelegramWorker, TelegramAuthorizationRequired
from cleaner.ui import CleanerUI, PALETTES


def test_qr_wait_armed_before_token_is_shown(monkeypatch):
    async def case():
        w = TelegramWorker.__new__(TelegramWorker)
        w.events = queue.Queue()
        ready = asyncio.Event()
        registered = False
        class QR:
            @property
            def url(self):
                assert registered
                ready.set()
                return 'tg://login?token=TEST_ONLY'
            async def wait(self):
                nonlocal registered
                registered = True
                await ready.wait()
                return SimpleNamespace(first_name='Test')
        w.client = SimpleNamespace(qr_login=AsyncMock(return_value=QR()))
        w._persist_session = Mock()
        assert await w._op_qr_login() == {'authorized': True, 'name': 'Test'}
        w._persist_session.assert_called_once()
        assert w.events.get_nowait()['kind'] == 'qr_ready'
    errors = types.ModuleType('telethon.errors')
    errors.SessionPasswordNeededError = type('SessionPasswordNeededError', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'telethon.errors', errors)
    asyncio.run(case())


def test_missing_user_never_persists_session(monkeypatch):
    async def case():
        w = TelegramWorker.__new__(TelegramWorker)
        w.events = queue.Queue()
        w.client = SimpleNamespace(qr_login=AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=None))))
        w._persist_session = Mock()
        with pytest.raises(TelegramAuthorizationRequired):
            await w._op_qr_login()
        w._persist_session.assert_not_called()
    errors = types.ModuleType('telethon.errors')
    errors.SessionPasswordNeededError = type('SessionPasswordNeededError', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'telethon.errors', errors)
    asyncio.run(case())


def test_qr_timeout_visible_in_panel_and_footer():
    ui = CleanerUI.__new__(CleanerUI)
    ui.settings = SimpleNamespace(language='ru')
    ui.qr_dialog_status = Mock()
    ui._close_qr_dialog = Mock()
    ui._set_status = Mock()
    ui._on_done('qr_login', {'expired': True})
    ui._close_qr_dialog.assert_called_once()
    message = ui._set_status.call_args.args[0]
    assert 'не получено вовремя' in message
    ui.qr_dialog_status.set.assert_called_once_with(message)


def test_qr_2fa_entry_is_visible_at_minimum_window_size():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        root.geometry('970x650')
        ui = CleanerUI.__new__(CleanerUI)
        ui.root = root
        ui.settings = SimpleNamespace(language='ru')
        ui.p = PALETTES['light']
        ui.login_stage = 1
        ui.password_var = tk.StringVar()
        ui.status_var = tk.StringVar()
        ui._close_qr_dialog = Mock()
        ui._render = Mock()
        ui._on_done('qr_login', {'need_password': True})
        assert ui.login_stage == 3
        ui._render.assert_called_once()
        # Reserve the actual sidebar, header and footer dimensions.
        tk.Frame(root, width=232).pack(side='left', fill='y')
        right = tk.Frame(root)
        right.pack(side='left', fill='both', expand=True)
        tk.Frame(right, height=70).pack(side='top', fill='x')
        tk.Frame(right, height=59).pack(side='bottom', fill='x')
        ui.body = tk.Frame(right)
        ui.body.pack(fill='both', expand=True, padx=24, pady=20)
        ui.pages = {}
        ui._build_welcome()
        ui.pages['welcome'].pack(fill='both', expand=True)
        root.update()
        assert ui.password_entry.winfo_ismapped()
        assert ui.password_entry.winfo_rooty() + ui.password_entry.winfo_height() < root.winfo_rooty() + root.winfo_height() - 59
        assert not hasattr(ui, 'qr_picture') and not hasattr(ui, 'code_entry')
        assert ui.password_entry.cget('show')
    finally:
        root.destroy()
