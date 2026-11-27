"""FlipZero 1.5.4: always-live tray + manual mark-read safety regressions."""
import asyncio
import queue
import tkinter as tk
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace

from cleaner.config import Settings, SettingsStore
from cleaner.ui import CleanerUI, PALETTES
from cleaner.service import TelegramWorker


class TrayStartupTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.ui = None

    def tearDown(self):
        try:
            if self.root.winfo_exists():
                self.root.destroy()
        except tk.TclError:
            pass

    def test_full_start_publishes_tray_with_visible_window_and_exit_only_on_explicit_command(self):
        settings = Settings()
        self.assertTrue(settings.close_to_tray)
        settings.close_to_tray = False  # saved from older release
        fake_store = MagicMock()
        fake_store.load.return_value = Settings()
        fake_history = MagicMock()
        fake_history.read.return_value = []
        fake_worker = MagicMock()
        fake_tray = MagicMock()
        fake_tray.start.return_value = True
        with patch('cleaner.ui.migrate_legacy', return_value=[]), \
             patch('cleaner.ui.SettingsStore', return_value=fake_store), \
             patch('cleaner.ui.SecretStore'), \
             patch('cleaner.ui.HistoryStore', return_value=fake_history), \
             patch('cleaner.ui.TelegramWorker', return_value=fake_worker), \
             patch('cleaner.ui.TrayController', return_value=fake_tray), \
             patch('cleaner.ui.startup_enabled', return_value=False):
            self.ui = CleanerUI(self.root)
        fake_tray.start.assert_called_once()
        self.assertNotEqual(self.root.state(), 'withdrawn')
        # X must not kill the backend or remove tray icon.
        self.ui._on_close()
        self.assertTrue(self.ui._tray_hidden)
        self.assertEqual(self.root.state(), 'withdrawn')
        fake_worker.shutdown.assert_not_called()
        fake_tray.stop.assert_not_called()
        # Reopening window must not create a duplicate tray icon.
        self.ui._restore_from_tray()
        self.assertEqual(self.root.state(), 'normal')
        self.ui._on_close()
        self.assertEqual(fake_tray.start.call_count, 3)  # start called; controller idempotent
        self.ui._quit_application()
        fake_worker.shutdown.assert_called_once()
        fake_tray.stop.assert_called_once()
        self.assertTrue(self.ui._closed)

    def test_tray_start_failure_never_hides_window(self):
        ui = CleanerUI.__new__(CleanerUI)
        ui.root = self.root
        ui.p = PALETTES['light']
        ui.settings = Settings()
        ui._tray_hidden = False
        ui._tray_ready = False
        ui._closed = False
        ui.tray = SimpleNamespace(start=lambda *a: False)
        with patch('cleaner.ui.messagebox.showerror') as showerror:
            ui._on_close()
        self.assertNotEqual(self.root.state(), 'withdrawn')
        self.assertFalse(ui._tray_hidden)
        showerror.assert_called_once()

    def test_persisted_false_close_setting_migrates_to_true(self):
        import tempfile, json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'settings.json'
            path.write_text(json.dumps({'close_to_tray': False, 'minimize_to_tray': True}), encoding='utf8')
            loaded = SettingsStore(path).load()
            self.assertTrue(loaded.close_to_tray)
            self.assertTrue(loaded.minimize_to_tray)
            loaded.close_to_tray = False
            SettingsStore(path).save(loaded)
            self.assertTrue(SettingsStore(path).load().close_to_tray)


class ManualButtonTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.ui = CleanerUI.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.settings = Settings(selected={'1', '2', '3', '4'}, protected={'2'}, hidden={'3'}, show_private=False)
        self.ui.dialogs = [
            {'id': '1', 'unread': 8, 'kind': 'channel'},
            {'id': '2', 'unread': 6, 'kind': 'channel'},
            {'id': '3', 'unread': 14, 'kind': 'channel'},
            {'id': '4', 'unread': 3, 'kind': 'private'},
        ]
        self.ui.authorized = True
        self.ui.busy = ''

    def tearDown(self):
        self.root.destroy()

    def test_manual_confirm_sends_only_safe_selected_chat(self):
        calls = []
        self.ui._mark = lambda ids, automatic: calls.append((ids, automatic))
        with patch('cleaner.ui.messagebox.askyesno', return_value=True) as prompt:
            self.ui._manual_mark()
        self.assertEqual(calls, [(['1'], False)])
        args = prompt.call_args[0]
        self.assertIn('1 чатов', args[1])
        self.assertIn('8', args[1])

    def test_manual_decline_makes_no_api_call(self):
        calls = []
        self.ui._mark = lambda ids, automatic: calls.append((ids, automatic))
        with patch('cleaner.ui.messagebox.askyesno', return_value=False):
            self.ui._manual_mark()
        self.assertEqual(calls, [])

    def test_manual_during_busy_does_not_start_second_pass(self):
        calls = []
        self.ui.busy = 'mark_read'
        self.ui._mark = lambda ids, automatic: calls.append((ids, automatic))
        with patch('cleaner.ui.messagebox.askyesno') as prompt:
            self.ui._manual_mark()
        self.assertEqual(calls, [])
        prompt.assert_not_called()

    def test_manual_without_account_does_not_request_read(self):
        self.ui.authorized = False
        calls = []
        self.ui._mark = lambda ids, automatic: calls.append((ids, automatic))
        with patch('cleaner.ui.messagebox.showinfo') as popup:
            self.ui._manual_mark()
        self.assertEqual(calls, [])
        popup.assert_called_once()


class CounterPrecheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests.test_v152 import MockClient
        self.client = MockClient()
        self.client.server_unread = 10
        self.worker = TelegramWorker.__new__(TelegramWorker)
        self.worker.client = self.client
        self.worker.dialogs = {str(self.client.dialog.id): self.client.dialog}
        self.worker.excluded_reasons = {}
        self.worker.events = queue.Queue()

    async def test_precheck_timeout_is_reported_and_does_not_falsely_claim_already_read(self):
        async def fail(ids):
            raise TimeoutError('Timed out')
        self.worker._op_refresh_unread_counts = fail
        from tests.test_v152 import FakeFloodWait
        import types, sys
        from unittest.mock import patch
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {'telethon': telethon, 'telethon.errors': errors}):
            result = await self.worker._op_mark_read(['-10073'])
        self.assertEqual(result['pending'], 1)
        self.assertEqual(result['already_read'], 0)
        self.assertEqual(result['processed'], 0)
        self.assertEqual(self.client.actions, [])
        self.assertTrue(result['errors'])

    async def test_empty_precheck_response_is_not_mistaken_for_zero(self):
        async def empty(ids):
            return {}
        self.worker._op_refresh_unread_counts = empty
        from tests.test_v152 import FakeFloodWait
        import types, sys
        telethon = types.ModuleType('telethon')
        telethon.__path__ = []
        errors = types.ModuleType('telethon.errors')
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {'telethon': telethon, 'telethon.errors': errors}):
            result = await self.worker._op_mark_read(['-10073'])
        self.assertEqual(result['pending'], 1)
        self.assertEqual(result['already_read'], 0)
        self.assertEqual(self.client.actions, [])
        self.assertIn('не вернул', result['preflight_error'])


if __name__ == '__main__':
    unittest.main()
