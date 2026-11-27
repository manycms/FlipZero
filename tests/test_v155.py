"""Regression tests for reduced API load, rate limiting and accurate UI in 1.5.5."""
import queue
import sys
import time
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cleaner.service import TelegramWorker


class FakeFloodWait(Exception):
    def __init__(self, seconds):
        self.seconds = seconds
        super().__init__(str(seconds))


class Peer:
    def __init__(self, ident):
        self.ident = ident


class InputDialogPeer:
    def __init__(self, peer):
        self.peer = peer


class GetPeerDialogsRequest:
    def __init__(self, peers):
        self.peers = peers


class CountingClient:
    def __init__(self, n=156, fail_preflight=False):
        self.dialogs = []
        self.unread = {}
        self.calls = 0
        self.full_scans = 0
        self.reads = []
        self.fail_preflight = fail_preflight
        for x in range(n):
            ident = -1000000000 - x
            self.dialogs.append(SimpleNamespace(
                id=ident, name=f'Channel {x}', unread_count=0,
                entity=Peer(ident), input_entity=Peer(ident),
                dialog=SimpleNamespace(unread_mark=False),
                is_user=False, is_group=False,
            ))
            self.unread[ident] = 1 if x in (0, 1) else 0

    async def is_user_authorized(self):
        return True

    async def get_dialogs(self, limit=None):
        self.full_scans += 1
        raise AssertionError('A full dialog scan must not happen on scheduled runs')

    async def __call__(self, request):
        self.calls += 1
        if self.fail_preflight:
            raise FakeFloodWait(15)
        return SimpleNamespace(dialogs=[SimpleNamespace(
            peer=Peer(item.peer.ident), unread_count=self.unread[item.peer.ident], unread_mark=False
        ) for item in request.peers])

    async def send_read_acknowledge(self, entity, max_id=0):
        self.reads.append(entity.ident)
        self.unread[entity.ident] = 0
        return True


class LoadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = CountingClient()
        self.worker = TelegramWorker.__new__(TelegramWorker)
        self.worker.client = self.client
        self.worker.dialogs = {str(d.id): d for d in self.client.dialogs}
        self.worker.excluded_reasons = {}
        self.worker.events = queue.Queue()
        self.worker._cooldown_until = 0.0
        self.ids = list(self.worker.dialogs)
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        telethon.functions = SimpleNamespace(messages=SimpleNamespace(GetPeerDialogsRequest=GetPeerDialogsRequest))
        telethon.types = SimpleNamespace(InputDialogPeer=InputDialogPeer)
        telethon.utils = SimpleNamespace(get_peer_id=lambda peer: peer.ident)
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        self.module_patch = patch.dict(sys.modules, {'telethon': telethon, 'telethon.errors': errors})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    async def test_156_chats_only_3_small_batches_no_648_dialog_scan(self):
        with patch('cleaner.service.asyncio.sleep', return_value=None):
            result = await self.worker._op_mark_read(self.ids)
        self.assertEqual(self.client.full_scans, 0)
        self.assertEqual(self.client.calls, 3)  # 2 read-only batches, 1 confirmation batch
        self.assertEqual(result['verified'], 2)
        self.assertEqual(result['already_read'], 154)
        self.assertEqual(result['processed'], 2)
        self.assertEqual(result['pending'], 0)
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(self.client.reads), 2)
        self.assertEqual(self.worker.dialogs[self.ids[0]].unread_count, 0)

    async def test_floodwait_stops_future_attempts_for_cooldown(self):
        self.client.fail_preflight = True
        result = await self.worker._op_mark_read(self.ids)
        self.assertEqual(result['processed'], 0)
        self.assertEqual(result['pending'], 156)
        self.assertEqual(result['flood_wait_seconds'], 15)
        self.assertGreaterEqual(result['cooldown_seconds'], 899)
        first = self.client.calls
        result2 = await self.worker._op_mark_read(self.ids)
        self.assertEqual(self.client.calls, first)
        self.assertEqual(result2['pending'], 156)
        self.assertEqual(result2['processed'], 0)
        self.assertEqual(self.client.reads, [])


class UIThrottleTests(unittest.TestCase):
    def test_manual_button_shows_pause_without_api_requests(self):
        import tkinter as tk
        from cleaner.ui import CleanerUI
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            ui = CleanerUI.__new__(CleanerUI)
            ui.root = root
            ui.authorized = True
            ui.busy = ''
            ui._telegram_cooldown_until = time.monotonic() + 600
            ui.settings = SimpleNamespace(language='ru')
            with patch('cleaner.ui.messagebox.showinfo') as show, patch.object(ui, '_allowed') as ids:
                ui._manual_mark()
            self.assertEqual(show.call_count, 1)
            ids.assert_not_called()
            self.assertIn('Telegram', show.call_args.args[1])
        finally:
            root.destroy()

    def test_auto_mode_does_not_poll_156_chats_every_minute(self):
        import tkinter as tk
        from cleaner.ui import CleanerUI
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            ui = CleanerUI.__new__(CleanerUI)
            ui.root = root
            ui.authorized = True
            ui.busy = ''
            ui._unread_refresh_busy = False
            ui._telegram_cooldown_until = 0.0
            ui._tray_hidden = False
            ui.settings = SimpleNamespace(auto_enabled=True, interval_minutes=5)
            ui.page = 'dashboard'
            with patch.object(ui, '_allowed') as ids:
                ui._begin_unread_refresh()
            ids.assert_not_called()
            self.assertGreater(ui._next_unread_refresh, time.monotonic() + 290)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
