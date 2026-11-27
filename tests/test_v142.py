"""v1.4.2: explainable results, latest-first journal and custom scrolling."""
import asyncio
import queue
import sys
import tkinter as tk
import types
import unittest
from unittest.mock import patch

from cleaner.log_view import JournalPanel, PillScrollbar, categorize
from cleaner.service import TelegramWorker
from cleaner.ui import PALETTES


class JournalModelTests(unittest.TestCase):
    def test_old_skipped_log_stays_historical_not_guessed(self):
        self.assertEqual(categorize({'mode':'info', 'message':'Результат: пропущено 143'}), 'result')
        self.assertEqual(categorize({'mode':'error', 'message':'Чат недоступен'}), 'error')

    def test_journal_newest_first_and_no_system_scrollbar(self):
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(str(e))
        try:
            root.geometry('680x500')
            panel = JournalPanel(root, PALETTES['light'], language='ru')
            panel.pack(fill='both', expand=True)
            panel.set_entries([
                {'time': '2026-11-18T20:00:00', 'mode': 'info', 'message':'Старая запись'},
                {'time': '2026-11-18T20:30:00', 'mode': 'error', 'message':'Новая ошибка'},
            ])
            root.update()
            text = panel.text.get('1.0', 'end')
            self.assertLess(text.index('Новая ошибка'), text.index('Старая запись'))
            self.assertEqual(panel.scroller.winfo_class(), 'Canvas')
            self.assertLess(abs(panel.scroller.first), 1e-9)
        finally:
            root.destroy()


class FakeDialog:
    def __init__(self, ident, unread):
        self.id=ident
        self.name=f'Chat {ident}'
        self.unread_count=unread
        self.is_user=False
        self.is_group=False
        self.entity=object()


class FakeClient:
    def __init__(self, dialogs):
        self.dialogs=dialogs
    async def is_user_authorized(self):
        return True
    async def get_dialogs(self, limit=None):
        return self.dialogs
    async def send_read_acknowledge(self, entity, max_id=0):
        for d in self.dialogs:
            if d.entity is entity:
                d.unread_count=0
        return True


class OutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_outcomes_explain_already_read_missing_and_verified(self):
        dialogs=[FakeDialog(-1001, 4), FakeDialog(-1002, 0)]
        worker=TelegramWorker.__new__(TelegramWorker)
        worker.client=FakeClient(dialogs)
        worker.dialogs={}
        worker.events=queue.Queue()
        telethon=types.ModuleType('telethon')
        telethon.__path__=[]
        errors=types.ModuleType('telethon.errors')
        errors.FloodWaitError=type('FloodWaitError', (Exception,), {})
        with patch.dict(sys.modules, {'telethon': telethon,'telethon.errors': errors}):
            with patch('cleaner.service.asyncio.sleep',return_value=None):
                result=await worker._op_mark_read(['-1001','-1002','-1003'])
        self.assertEqual(result['outcomes']['-1001'], 'verified')
        self.assertEqual(result['outcomes']['-1002'], 'already_read')
        self.assertEqual(result['outcomes']['-1003'], 'missing')
        self.assertEqual(result['pending'], 0)
        self.assertEqual(result['skipped'], 2)  # Backward compatibility, not shown as one reason.


if __name__ == '__main__':
    unittest.main()
