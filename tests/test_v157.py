"""FlipZero v1.5.7: visible diagnostics panel, topic data and read-only behavior."""
from __future__ import annotations

import queue
import sys
import tkinter as tk
import types
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from cleaner.diagnostics_view import DiagnosticsWindow, summarize_inspection
from cleaner.forum_topics import topic_outcome_labels
from cleaner.service import TelegramWorker
from cleaner.ui import CleanerUI, PALETTES, APP_VERSION
from tests.test_v156 import (Peer, FakeClient, GetForumTopicsRequest, GetPeerDialogsRequest,
                             ReadDiscussionRequest, InputDialogPeer)


class TopicOutcomeTests(unittest.TestCase):
    def test_states_from_before_after_server_values(self):
        before = [{'id': 1, 'unread': 0}, {'id': 2, 'unread': 10},
                  {'id': 3, 'unread': 4}, {'id': 4, 'unread': 2}]
        after = [{'id': 1, 'unread': 0}, {'id': 2, 'unread': 0}, {'id': 3, 'unread': 1}]
        self.assertEqual(topic_outcome_labels(before, after), {
            1: 'already_read', 2: 'verified', 3: 'still_unread', 4: 'not_verified'})

    def test_missing_topic_error_not_claimed_to_be_zero(self):
        info = summarize_inspection({'is_forum': True, 'snapshot_unread': 0,
                                     'server_unread': 0, 'topic_error': 'FloodWait'})
        self.assertIsNone(info['topics_total'])
        self.assertIsNone(info['messages_unread'])
        self.assertFalse(info['mismatch'])

    def test_server_snapshot_and_forum_totals(self):
        info = summarize_inspection({'is_forum': True, 'snapshot_unread': 0,
                                     'server_unread': 2,
                                     'topic_details': [{'id': 3, 'unread': 7},
                                                       {'id': 4, 'unread': 0}]})
        self.assertTrue(info['mismatch'])
        self.assertEqual(info['topics_total'], 2)
        self.assertEqual(info['topics_unread'], 1)
        self.assertEqual(info['messages_unread'], 7)


class DiagnosticWindowsTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'No GUI: {exc}')
        self.root.withdraw()
        self.calls = []
        self.dialogs = [
            {'id':'-1001','name':'Большая форум-группа','kind':'group','is_forum':True, 'unread':0},
            {'id':'-1002','name':'Обычная группа','kind':'group','is_forum':False, 'unread':3},
            {'id':'-1003','name':'Новости авто','kind':'channel','is_forum':False,'unread':4},
        ]
        self.win = DiagnosticsWindow(self.root, PALETTES['light'], language='ru',
                                     dialogs=self.dialogs, on_check=lambda ident:self.calls.append(ident),
                                     last_outcomes={'-1001':'verified'},
                                     last_topic_outcomes={'-1001': {10:'verified', 15:'still_unread'}})
        self.win.update_idletasks()

    def tearDown(self):
        if hasattr(self, 'win') and self.win.winfo_exists():
            self.win.destroy()
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_visible_selection_and_check_callback(self):
        self.assertTrue(self.win.select_dialog('-1001'))
        self.win.check()
        self.assertEqual(self.calls, ['-1001'])
        self.assertIsNone(self.win.current_result)  # no fake success before Telegram responds

    def test_search_and_forum_filter(self):
        self.win.only_forum.set(True)
        self.win.update_idletasks()
        self.assertEqual([str(d['id']) for d in self.win._visible], ['-1001'])
        self.win.search_var.set('несуществующий')
        self.win.update_idletasks()
        self.assertEqual(self.win._visible, [])
        self.assertTrue(self.win.select_dialog('-1002'))  # opens excluded chat through clear filters

    def test_render_topic_list_and_honest_labels(self):
        self.win.select_dialog('-1001')
        self.win.set_busy(True)
        result = {'id':'-1001', 'name':'Большая форум-группа', 'server_unread':0,
                  'snapshot_unread':1, 'is_forum':True, 'topic_error':None,
                  'topic_details': [{'id':10,'name':'Общая','unread':0},
                                    {'id':15,'name':'Новости','unread':9}],
                  'topic_overview':{'total':2,'unread_topics':1,'unread_messages':9}}
        self.assertTrue(self.win.show_result(result))
        self.assertEqual(self.win.topics_var.get(), '9')
        self.assertEqual(self.win.unread_topics_var.get(), '1')
        self.assertIn('Сверка выполнена', self.win.status_var.get())
        self.win.update()
        self.assertGreater(self.win.topic_canvas.find_all().__len__(), 0)

    def test_stale_inspection_not_overwrite_other_selected_chat(self):
        self.win.select_dialog('-1001')
        self.win.select_dialog('-1002')
        self.assertFalse(self.win.show_result({'id':'-1001','is_forum':True}))
        self.assertIsNone(self.win.current_result)

    def test_ui_button_uses_same_diagnostic_handler(self):
        # Keep the test local: don't start worker or log into Telegram.
        app = CleanerUI.__new__(CleanerUI)
        app.root = self.root
        app.authorized = True
        app.dialogs = self.dialogs
        app.settings = NS(language='ru', theme='light')
        app.p = PALETTES['light']
        app.last_chat_results = {}
        app.last_topic_results = {}
        app.diagnostics_window = None
        panel = app._open_diagnostics('-1001')
        self.assertEqual(panel.current_id, '-1001')
        self.assertIs(app._open_diagnostics(), panel)
        panel._close()
        self.assertIsNone(app.diagnostics_window)


class InspectServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_topic_details_read_only(self):
        fake = FakeClient()
        d = NS(id=-1001, name='Forum', entity=NS(forum=True),
               input_entity=Peer(-1001), unread_count=0,
               dialog=NS(unread_mark=False))
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = fake
        worker.dialogs = {'-1001': d}
        worker._cooldown_until = 0.0
        fake_telethon = types.ModuleType('telethon')
        fake_telethon.__path__ = []
        fake_telethon.functions = NS(messages=NS(GetPeerDialogsRequest=GetPeerDialogsRequest,
                       GetForumTopicsRequest=GetForumTopicsRequest, ReadDiscussionRequest=ReadDiscussionRequest))
        fake_telethon.types = NS(InputDialogPeer=InputDialogPeer)
        with patch.dict(sys.modules, {'telethon':fake_telethon}), patch(
              'cleaner.service.asyncio.sleep', return_value=None):
            data = await worker._op_inspect_dialog('-1001')
        self.assertEqual(len(data['topic_details']), 3)
        self.assertEqual(data['topic_details'][1]['name'], 'Новости')
        self.assertEqual(data['topic_details'][1]['unread'], 8)
        self.assertNotIn('ReadDiscussionRequest', fake.calls)


if __name__ == '__main__':
    unittest.main()
