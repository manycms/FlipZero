"""Tests for confirmed-current read state and single-chat diagnostics in v1.5.2."""
import queue
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cleaner.service import TelegramWorker


class FakePeer:
    def __init__(self, ident):
        self.ident = ident

class InputDialogPeer:
    def __init__(self, peer):
        self.peer = peer

class GetPeerDialogsRequest:
    def __init__(self, peers):
        self.peers = peers

class FakeFloodWait(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


class MockClient:
    def __init__(self):
        self.dialog = SimpleNamespace(
            id=-10073, name="Банзай Авто", unread_count=0,
            entity=SimpleNamespace(forum=False), input_entity=FakePeer(-10073),
            dialog=SimpleNamespace(unread_mark=False),
            is_user=False, is_group=False,
        )
        self.server_unread = 10
        self.actions = []

    async def is_user_authorized(self):
        return True

    async def get_dialogs(self, limit=None):
        return [self.dialog]

    async def __call__(self, req):
        return SimpleNamespace(dialogs=[SimpleNamespace(
            peer=FakePeer(p.peer.ident), unread_count=self.server_unread,
            unread_mark=False, top_message=130, read_inbox_max_id=120,
            unread_mentions_count=0, unread_reactions_count=0,
        ) for p in req.peers])

    async def send_read_acknowledge(self, entity, max_id=None):
        self.actions.append((entity, max_id))
        self.server_unread = 0
        return True


class ServerReadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = MockClient()
        self.worker = TelegramWorker.__new__(TelegramWorker)
        self.worker.client = self.client
        self.worker.dialogs = {str(self.client.dialog.id): self.client.dialog}
        self.worker.events = queue.Queue()
        self.worker.excluded_reasons = {}
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        telethon.functions = SimpleNamespace(messages=SimpleNamespace(GetPeerDialogsRequest=GetPeerDialogsRequest))
        telethon.types = SimpleNamespace(InputDialogPeer=InputDialogPeer)
        telethon.utils = SimpleNamespace(get_peer_id=lambda peer: peer.ident)
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        self._telethon = patch.dict(sys.modules, {'telethon': telethon, 'telethon.errors': errors})
        self._telethon.start()
        self.addCleanup(self._telethon.stop)

    async def test_readonly_inspection_exposes_mismatch_not_content(self):
        result = await self.worker._op_inspect_dialog('-10073')
        self.assertEqual(result['snapshot_unread'], 0)
        self.assertEqual(result['server_unread'], 10)
        self.assertEqual(result['read_inbox_max_id'], 120)
        self.assertEqual(result['top_message_id'], 130)
        self.assertEqual(self.client.actions, [])
        self.assertNotIn('session', result)

    async def test_mark_read_does_not_skip_zero_snapshot_if_server_has_ten(self):
        with patch('cleaner.service.asyncio.sleep', return_value=None):
            result = await self.worker._op_mark_read(['-10073'])
        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['verified'], 1)
        self.assertEqual(result['already_read'], 0)
        self.assertEqual(len(result['preflight_mismatches']), 1)
        self.assertEqual(self.client.actions, [(self.client.dialog.entity, 0)])

    async def test_explicit_force_mark_one_when_both_counters_zero(self):
        self.client.server_unread = 0
        with patch('cleaner.service.asyncio.sleep', return_value=None):
            result = await self.worker._op_force_mark_one('-10073')
        self.assertTrue(result['verified'])
        self.assertEqual(self.client.actions, [(self.client.dialog.entity, 0)])


if __name__ == '__main__':
    unittest.main()

class AdditionalReadSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_flood_wait_during_precheck_stops_all_writes(self):
        client = MockClient()
        client.server_unread = 10
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = client
        worker.dialogs = {str(client.dialog.id): client.dialog}
        worker.events = queue.Queue()
        worker.excluded_reasons = {}
        async def blocked(_ids):
            raise FakeFloodWait(30)
        worker._op_refresh_unread_counts = blocked
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {'telethon': telethon, 'telethon.errors': errors}):
            result = await worker._op_mark_read(['-10073'])
        self.assertEqual(result['pending'], 1)
        self.assertEqual(result['flood_wait_seconds'], 30)
        self.assertEqual(client.actions, [])

    def test_context_has_diagnostic_and_force_callbacks(self):
        import tkinter as tk
        from cleaner.chat_list import VirtualChatList
        from cleaner.ui import PALETTES
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            selected = []
            table = VirtualChatList(root, PALETTES['light'],
                                    on_select=lambda *_: None,
                                    on_protect=lambda *_: None,
                                    on_diagnose=lambda ident: selected.append(('inspect', ident)),
                                    on_force_mark=lambda ident: selected.append(('force', ident)))
            self.assertTrue(callable(table.on_diagnose))
            self.assertTrue(callable(table.on_force_mark))
            table.on_diagnose('-10073')
            self.assertEqual(selected, [('inspect', '-10073')])
        finally:
            root.destroy()
