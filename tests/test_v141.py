"""v1.4.1 regression tests for modern controls and verified marking."""
import asyncio
import queue
import sys
import tkinter as tk
import types
import unittest
from unittest.mock import patch

from cleaner.ui import CleanerUI
from cleaner.service import TelegramWorker


class FlatControlsTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.app = CleanerUI(self.root)
        self.app.authorized = True
        self.app.account_name = 'Demo'
        self.app.page = 'chats'
        self.app.dialogs = [{'id': '1', 'name': 'Test', 'kind': 'channel', 'unread': 3}]
        self.app._render()
        self.root.geometry('970x650+10+10')
        self.root.update_idletasks()

    def tearDown(self):
        if hasattr(self, 'app'):
            self.app.worker.shutdown()
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_filter_is_custom_no_native_combobox(self):
        self.assertEqual(self.app.filter_button.winfo_class(), 'Button')
        self.assertEqual(str(self.app.filter_button.cget('highlightthickness')), '0')
        self.app._choose_filter('channel', 'Каналы')
        self.assertEqual(self.app.filter_var.get(), 'channel')
        self.assertEqual(self.app.filter_display.get(), 'Каналы')

    def test_compact_action_remains_inside_window(self):
        button = self.app.manual_button
        self.root.update_idletasks()
        self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                             self.root.winfo_rootx() + self.root.winfo_width() + 2)
        self.assertGreater(button.winfo_width(), 200)

    def test_no_duplicate_header_title_after_login(self):
        self.assertFalse(self.app.header_title.winfo_manager())
        self.assertEqual(self.app.page, 'chats')


class VerifiedReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_manually_marked_unread_with_zero_count_is_not_skipped(self):
        entity = object()
        class FakeDialog:
            def __init__(self):
                self.id, self.name, self.entity, self.unread_count = -144, 'Marked unread', entity, 0
                self.is_user, self.is_group = False, False
                self.dialog = types.SimpleNamespace(unread_mark=True)
        d=FakeDialog()
        class FakeClient:
            def __init__(self): self.calls = 0
            async def is_user_authorized(self): return True
            async def get_dialogs(self, limit=None): return [d]
            async def send_read_acknowledge(self, e, max_id=None):
                self.calls += 1
                d.dialog.unread_mark = False
                return True
        client = FakeClient()
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.events, worker.dialogs = client, queue.Queue(), {}
        telethon = types.ModuleType('telethon');telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        class FloodWaitError(Exception): pass
        errors.FloodWaitError = FloodWaitError
        with patch.dict(sys.modules, {'telethon':telethon,'telethon.errors':errors}):
            with patch('cleaner.service.asyncio.sleep', return_value=None):
                result = await worker._op_mark_read(['-144'])
        self.assertEqual(client.calls, 1)
        self.assertEqual(result['verified'], 1)
        self.assertEqual(result['already_read'], 0)

if __name__ == '__main__':
    unittest.main()
