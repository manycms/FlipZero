"""v1.2.0 Telegram login delivery information and inline QR flow regression tests."""
import asyncio
import queue
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import sys
import types

from cleaner.service import TelegramWorker, code_delivery_info
from cleaner.ui import CleanerUI, PALETTES


class SentCodeTypeApp: pass
class SentCodeTypeSms: pass
class SentCodeTypeEmailCode: pass
class SentCodeTypeFirebaseSms: pass
class CodeTypeSms: pass


class DeliveryTests(unittest.TestCase):
    def test_telegram_app_delivery_is_recognized(self):
        response = SimpleNamespace(type=SentCodeTypeApp(), next_type=CodeTypeSms(), timeout=45)
        self.assertEqual(code_delivery_info(response), {"delivery": "telegram", "next_delivery": "unknown", "wait_seconds": 45})

    def test_email_and_sms_and_mobile_delivery(self):
        for typ, expected in ((SentCodeTypeSms, "sms"), (SentCodeTypeEmailCode, "email"),
                              (SentCodeTypeFirebaseSms, "official_mobile")):
            self.assertEqual(code_delivery_info(SimpleNamespace(type=typ()))["delivery"], expected)

    def test_unexpected_delivery_never_leaks_server_data(self):
        class Exotic:
            def __repr__(self): return 'secret-parameter'
        result = code_delivery_info(SimpleNamespace(type=Exotic(), timeout='secret'))
        self.assertEqual(result["delivery"], "unknown")
        self.assertIsNone(result["wait_seconds"])
        self.assertNotIn('secret', str(result))


class FakeQR:
    def __init__(self, *, fail=False):
        self.url = 'tg://login?token=NONSECRET_TEST_TOKEN'
        self.fail = fail
    async def wait(self, timeout=None):
        assert timeout is None
        await asyncio.sleep(0)
        if self.fail:
            raise asyncio.TimeoutError()
        return SimpleNamespace(first_name='Demo', last_name='User')


class QRWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_qr_token_is_only_emitted_to_gui_and_success_persists_session(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = SimpleNamespace(qr_login=AsyncMock(return_value=FakeQR()))
        worker.events = queue.Queue()
        persisted = []
        worker._persist_session = lambda: persisted.append(True)
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_errors = types.ModuleType('telethon.errors')
        fake_errors.SessionPasswordNeededError = type('SessionPasswordNeededError', (Exception,), {})
        with patch.dict(sys.modules, {'telethon': fake_telethon, 'telethon.errors': fake_errors}):
            result = await worker._op_qr_login()
        self.assertEqual(result, {'authorized': True, 'name': 'Demo User'})
        self.assertEqual(worker.events.get_nowait()['kind'], 'qr_ready')
        self.assertEqual(persisted, [True])

    async def test_qr_expiration_is_reported_without_persisting(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = SimpleNamespace(qr_login=AsyncMock(return_value=FakeQR(fail=True)))
        worker.events = queue.Queue()
        worker._persist_session = lambda: self.fail('should not save unauthorized session')
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_errors = types.ModuleType('telethon.errors')
        fake_errors.SessionPasswordNeededError = type('SessionPasswordNeededError', (Exception,), {})
        with patch.dict(sys.modules, {'telethon': fake_telethon, 'telethon.errors': fake_errors}):
            result = await worker._op_qr_login()
        self.assertEqual(result, {'expired': True})

    async def test_qr_2fa_handoff_does_not_persist_before_password(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_errors = types.ModuleType('telethon.errors')
        class SessionPasswordNeededError(Exception): pass
        fake_errors.SessionPasswordNeededError = SessionPasswordNeededError
        class NeedPasswordQR(FakeQR):
            async def wait(self, timeout=None):
                raise SessionPasswordNeededError()
        worker.client = SimpleNamespace(qr_login=AsyncMock(return_value=NeedPasswordQR()))
        worker.events = queue.Queue()
        worker._persist_session = lambda: self.fail('should not persist without 2FA')
        with patch.dict(sys.modules, {'telethon': fake_telethon, 'telethon.errors': fake_errors}):
            result = await worker._op_qr_login()
        self.assertEqual(result, {'need_password': True})

    async def test_code_delivery_is_sent_to_ui(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        sent = SimpleNamespace(type=SentCodeTypeApp(), phone_code_hash='hashTEST', next_type=None, timeout=30)
        worker.client = SimpleNamespace(send_code_request=AsyncMock(return_value=sent))
        result = await worker._op_request_code('+79991234567')
        self.assertEqual(result['delivery'], 'telegram')
        self.assertEqual(worker.phone_code_hash, 'hashTEST')

    async def test_phone_formatting_is_normalized(self):
        worker = TelegramWorker.__new__(TelegramWorker)
        sent = SimpleNamespace(type=SentCodeTypeSms(), phone_code_hash='hashTEST', timeout=45)
        worker.client = SimpleNamespace(send_code_request=AsyncMock(return_value=sent))
        await worker._op_request_code('+7 (999) 123-45-67')
        worker.client.send_code_request.assert_awaited_with('+79991234567')


class QRWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'No display: {exc}')
        self.ui = CleanerUI.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.settings = SimpleNamespace(language='ru', theme='light', selected=set(), protected=set(), show_private=False)
        self.ui.p = PALETTES['light']
        self.ui.worker = SimpleNamespace(cancel_qr=lambda: None)
        self.ui.status_var = tk.StringVar()
        self.ui.api_id_var = tk.StringVar()
        self.ui.api_hash_var = tk.StringVar()
        self.ui.phone_var = tk.StringVar(value='+7')
        self.ui.code_var = tk.StringVar()
        self.ui.password_var = tk.StringVar()
        self.ui.code_delivery_text = ''
        self.ui.login_stage = 1
        self.ui.body = tk.Frame(self.root, bg=self.ui.p['bg'])
        self.ui.body.pack(fill='both', expand=True)
        self.ui.pages = {}
        self.ui._build_welcome()
        self.ui.pages['welcome'].pack(fill='both', expand=True)
        self.root.update()

    def tearDown(self):
        if hasattr(self, 'ui'):
            self.ui._close_qr_dialog()
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_inline_qr_renders_and_can_be_cleared(self):
        self.ui._show_qr_dialog()
        self.ui._render_qr('tg://login?token=NONSECRET_TEST_TOKEN')
        self.root.update()
        self.assertTrue(hasattr(self.ui, 'qr_picture'))
        self.assertIsNotNone(self.ui.qr_image)
        self.ui._close_qr_dialog()
        self.assertIsNone(self.ui.qr_image)
        self.assertIn('QR', self.ui.qr_picture.cget('text'))


if __name__ == '__main__':
    unittest.main()
