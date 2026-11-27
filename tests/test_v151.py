"""Regression tests for live unread counters and last-run status (FlipZero 1.5.1)."""
import asyncio
import queue
import sys
import tkinter as tk
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cleaner.service import TelegramWorker, dialog_info
from cleaner.ui import CleanerUI, PALETTES


class FakePeer:
    def __init__(self, ident):
        self.ident = ident

class FakeInputDialogPeer:
    def __init__(self, peer):
        self.peer = peer

class FakeGetPeerDialogsRequest:
    def __init__(self, peers):
        self.peers = peers

class FakeClient:
    def __init__(self, dialogs):
        self.dialogs = dialogs
        self.calls = []

    async def is_user_authorized(self):
        return True

    async def __call__(self, request):
        self.calls.append(request)
        return SimpleNamespace(dialogs=[SimpleNamespace(
            peer=FakePeer(p.peer.ident), unread_count=10,
            unread_mark=False) for p in request.peers])

class CounterWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_read_state_recovers_new_messages_when_cached_snapshot_is_zero(self):
        d = SimpleNamespace(id=-10042, input_entity=FakePeer(-10042), unread_count=0)
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = FakeClient([d])
        worker.dialogs = {str(d.id): d}
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_telethon.functions = SimpleNamespace(messages=SimpleNamespace(GetPeerDialogsRequest=FakeGetPeerDialogsRequest))
        fake_telethon.types = SimpleNamespace(InputDialogPeer=FakeInputDialogPeer)
        fake_telethon.utils = SimpleNamespace(get_peer_id=lambda peer: peer.ident)
        with patch.dict(sys.modules, {'telethon': fake_telethon}):
            fresh = await worker._op_refresh_unread_counts(['-10042'])
        self.assertEqual(fresh, {'-10042': {'unread': 10, 'unread_mark': False}})
        self.assertEqual(d.unread_count, 0)  # Never mutates old Telethon snapshot.

    async def test_many_chats_are_batched_below_telegram_limit(self):
        dialogs = {str(-100000-i): SimpleNamespace(id=-100000-i, input_entity=FakePeer(-100000-i))
                   for i in range(190)}
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = FakeClient(dialogs.values())
        worker.dialogs = dialogs
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_telethon.functions = SimpleNamespace(messages=SimpleNamespace(GetPeerDialogsRequest=FakeGetPeerDialogsRequest))
        fake_telethon.types = SimpleNamespace(InputDialogPeer=FakeInputDialogPeer)
        fake_telethon.utils = SimpleNamespace(get_peer_id=lambda peer: peer.ident)
        with patch.dict(sys.modules, {'telethon': fake_telethon}):
            result = await worker._op_refresh_unread_counts(list(dialogs))
        self.assertEqual(len(result), 190)
        self.assertEqual([len(req.peers) for req in worker.client.calls], [90, 90, 10])

    async def test_missing_chat_is_not_optimistically_set_to_zero(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = FakeClient([])
        worker.dialogs = {}
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_telethon.functions = SimpleNamespace(messages=SimpleNamespace(GetPeerDialogsRequest=FakeGetPeerDialogsRequest))
        fake_telethon.types = SimpleNamespace(InputDialogPeer=FakeInputDialogPeer)
        fake_telethon.utils = SimpleNamespace(get_peer_id=lambda peer: peer.ident)
        with patch.dict(sys.modules, {'telethon': fake_telethon}):
            result = await worker._op_refresh_unread_counts(['-10042'])
        self.assertEqual(result, {})
        self.assertEqual(worker.client.calls, [])

    def test_dialog_info_tracks_manual_unread_mark(self):
        d = SimpleNamespace(id=1, name='Example', unread_count=0,
                            is_user=False, is_group=False,
                            dialog=SimpleNamespace(unread_mark=True))
        self.assertTrue(dialog_info(d)['unread_mark'])

class DisplayTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.ui = CleanerUI.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.p = PALETTES['light']
        self.ui.settings = SimpleNamespace(language='ru')
        self.ui.dialogs = [{'id': '-10042', 'name': 'Банзай Авто', 'unread': 0, 'kind': 'channel'}]
        self.ui.unread_sync_var = tk.StringVar()
        self.ui.authorized = True
        self.ui._populate_chats = lambda: None
        self.ui._update_counters = lambda: None

    def tearDown(self):
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_server_update_0_to_10_updates_local_counter(self):
        self.ui._apply_unread_counts({'-10042': {'unread': 10, 'unread_mark': False}})
        self.assertEqual(self.ui.dialogs[0]['unread'], 10)
        self.assertIn('Telegram:', self.ui.unread_sync_var.get())

if __name__ == '__main__':
    unittest.main()
