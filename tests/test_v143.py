"""v1.4.3: no ghost group processing, local-only hide and timestamped exports."""
import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import tkinter as tk
import unittest
import queue

from cleaner.dialog_filter import split_active_dialogs, unavailable_reason
from cleaner.config import Settings, SettingsStore
from cleaner.chat_list import filtered_dialogs, VirtualChatList
from cleaner.exports import export_filename
from cleaner.service import TelegramWorker
from cleaner.ui import CleanerUI, PALETTES


def fake_dialog(ident, kind='group', **flags):
    entity = SimpleNamespace(**flags)
    return SimpleNamespace(id=ident, name=f'Chat {ident}', entity=entity,
                           unread_count=7, is_user=(kind=='private'), is_group=(kind=='group'))


class FilterTests(unittest.TestCase):
    def test_no_longer_subscribed_are_filtered_not_deleted(self):
        valid=fake_dialog(1)
        archived=fake_dialog(2, folder_id=1)
        left=fake_dialog(3,left=True)
        kicked=fake_dialog(4,kicked=True)
        deactivated=fake_dialog(5,deactivated=True)
        migrated=fake_dialog(6,migrated_to=object())
        forbidden=fake_dialog(7)
        forbidden.entity=type('ChannelForbidden',(),{})()
        active,reasons,excluded=split_active_dialogs([valid,archived,left,kicked,deactivated,migrated,forbidden])
        self.assertEqual([d.id for d in active],[1,2])
        self.assertEqual(set(excluded), {'3','4','5','6','7'})
        self.assertEqual(reasons['left'],1)
        self.assertEqual(reasons['migrated'],1)

    def test_empty_unread_is_not_reason_to_hide(self):
        d=fake_dialog(2)
        d.unread_count=0
        self.assertIsNone(unavailable_reason(d))

    def test_settings_hidden_roundtrip_and_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SettingsStore(Path(tmp)/'settings.json')
            s=Settings(selected={'1','2','3'}, protected={'3'})
            self.assertTrue(s.toggle_hidden('1'))
            store.save(s)
            r=store.load()
            self.assertEqual(r.hidden,{'1'})
            self.assertEqual(r.allowed_ids([{'id':'1','kind':'group'},{'id':'2','kind':'channel'}]),['2'])
            self.assertFalse(r.toggle_selected('1'))
            self.assertFalse(r.toggle_hidden('1'))
            self.assertTrue(r.toggle_selected('1'))

    def test_hidden_filter_shows_hidden_even_for_private_chat(self):
        s=Settings(hidden={'1'},selected={'2'},show_private=False)
        dialogs=[{'id':'1','name':'Secret','kind':'private','unread':1},
                 {'id':'2','name':'Public','kind':'channel','unread':2}]
        self.assertEqual([d['id'] for d in filtered_dialogs(dialogs,s,'','all')], ['2'])
        self.assertEqual([d['id'] for d in filtered_dialogs(dialogs,s,'','hidden')], ['1'])

    def test_export_windows_filename(self):
        self.assertEqual(export_filename(datetime(2026,11,19,8,34,26)), 'FlipZero-2026-11-19_08-34-26.txt')
        self.assertNotIn(':',export_filename())


class ServiceFilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_dialogs_filters_left_and_reports_count(self):
        active=fake_dialog(-1001, kind='channel')
        left=fake_dialog(-1002, left=True)
        client=SimpleNamespace(is_user_authorized=lambda:asyncio.sleep(0,True),
                               get_dialogs=lambda limit=None:asyncio.sleep(0,[active,left]))
        worker=TelegramWorker.__new__(TelegramWorker)
        worker.client=client
        worker.dialogs={}
        result=await worker._op_list_dialogs()
        self.assertEqual([item['id'] for item in result['dialogs']],['-1001'])
        self.assertEqual(result['excluded'],{'left':1})
        self.assertEqual(set(worker.dialogs),{'-1001'})


class GuiHiddenTests(unittest.TestCase):
    def test_hide_restore_via_ui_callback(self):
        try: root=tk.Tk()
        except tk.TclError as e: self.skipTest(str(e))
        try:
            app=CleanerUI.__new__(CleanerUI)
            app.root=root
            app.authorized=True
            app.busy=''
            app.p=PALETTES['light']
            app.settings=Settings(selected={'1'})
            app.dialogs=[{'id':'1','kind':'channel','name':'Test','unread':12}]
            app.settings_store=SimpleNamespace(save=lambda s: None)
            app.status_var=tk.StringVar()
            app.history=SimpleNamespace(append=lambda *a,**kw: None)
            app._populate_chats=lambda:None
            app.chat_table=SimpleNamespace(hidden_ids=set())
            app._toggle_hidden_row('1')
            self.assertEqual(app.settings.hidden,{'1'})
            self.assertEqual(app.settings.selected,set())
            app._toggle_hidden_row('1')
            self.assertEqual(app.settings.hidden,set())
        finally: root.destroy()

    def test_export_uses_timestamped_default(self):
        try: root=tk.Tk()
        except tk.TclError as e: self.skipTest(str(e))
        try:
            app=CleanerUI.__new__(CleanerUI)
            app.root=root
            app.settings=Settings()
            app.p=PALETTES['light']
            app.history=SimpleNamespace(read=lambda:[{'time':'2026-11-18T22:00:00','message':'Test'}])
            with tempfile.TemporaryDirectory() as tmp:
                dest=Path(tmp)/'export.txt'
                with patch('cleaner.ui.filedialog.asksaveasfilename', return_value=str(dest)) as fd:
                    app._export_logs()
                self.assertTrue(fd.call_args.kwargs['initialfile'].startswith('FlipZero-'))
                self.assertEqual(dest.read_text('utf-8-sig').strip(),'[2026-11-18T22:00:00] Test')
        finally: root.destroy()


if __name__ == '__main__': unittest.main()
