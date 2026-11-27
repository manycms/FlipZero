"""1.5.8 diagnostics action, unified scroll and safety regression."""
from __future__ import annotations
import tkinter as tk
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from cleaner.diagnostic_picker import DiagnosticChatPicker, visible_picker_rows
from cleaner.diagnostics_view import DiagnosticsWindow
from cleaner.log_view import PillScrollbar
from cleaner.ui import CleanerUI, PALETTES


class VirtualPickerTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry("580x650+100+100")
        self.picker = DiagnosticChatPicker(self.root, PALETTES['light'], on_choose=lambda ident: None)
        self.picker.pack(fill='both', expand=True)
        self.root.update()

    def tearDown(self):
        if hasattr(self,'root'):
            self.root.destroy()

    def test_same_scrollbar_as_journal_and_settings(self):
        self.assertIsInstance(self.picker.scrollbar, PillScrollbar)
        self.assertEqual(int(self.picker.scrollbar.cget('width')), 16)

    def test_only_visible_items_rendered_and_selection_from_long_list(self):
        rows = [{'id':str(i), 'name':f'Topic Chat {i}', 'kind':'channel','is_forum':i%5==0}
                for i in range(10000)]
        self.picker.set_rows(rows)
        self.root.update_idletasks()
        self.assertEqual(self.picker.visible_count,10000)
        self.assertLess(len(self.picker.canvas.find_withtag('paint')),110)
        self.assertTrue(self.picker.select_id('5000'))
        self.root.update_idletasks()
        self.assertEqual(self.picker.active_id,'5000')
        self.assertLess(len(self.picker.canvas.find_withtag('paint')),110)

    def test_user_selection_and_filter(self):
        calls=[]
        self.picker.on_choose=lambda id:calls.append(id)
        self.picker.set_rows([{'id':'a','name':'One','kind':'group'}, {'id':'b','name':'Two','kind':'channel'}])
        self.assertTrue(self.picker.select_id('b'))
        self.assertEqual(calls,['b'])
        self.assertFalse(self.picker.select_id('missing'))


class DiagnosticActionTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.calls=[]
        self.rows=[{'id':'-1001','name':'Forum','kind':'group','is_forum':True,'unread':8},
                   {'id':'-1002','name':'Protected','kind':'channel','is_forum':False,'unread':5}]
        self.win=DiagnosticsWindow(self.root,PALETTES['light'],language='ru', dialogs=self.rows,
                                   on_check=lambda id:self.calls.append(('check',id)),
                                   on_mark=lambda id:self.calls.append(('mark',id)))
        self.win.select_dialog('-1001')
        self.win.update_idletasks()

    def tearDown(self):
        if hasattr(self,'win') and self.win.winfo_exists():
            self.win.destroy()
        if hasattr(self,'root'):
            self.root.destroy()

    def _result(self):
        return {'id':'-1001','name':'Forum','is_forum':True,'server_unread':0,
                'snapshot_unread':0,'topic_error':None,
                'topic_details':[{'id':1,'name':'Topic one','unread':8}]}

    def test_action_requires_fresh_inspection_and_targets_one_chat(self):
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')
        self.win.mark_current()
        self.assertEqual(self.calls,[])
        self.win.show_result(self._result())
        self.assertEqual(self.win.mark_button.cget('state'),'normal')
        self.win.mark_current()
        self.assertEqual(self.calls,[('mark','-1001')])

    def test_switching_chat_clears_old_snapshot_and_disables_mark(self):
        self.win.show_result(self._result())
        self.win.select_dialog('-1002')
        self.assertIsNone(self.win.current_result)
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')

    def test_busy_state_disables_action_and_auto_processing(self):
        self.win.show_result(self._result())
        self.win.set_processing(True)
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')
        self.assertEqual(self.win.check_button.cget('state'),'disabled')
        self.win.set_processing(False)
        self.assertEqual(self.win.mark_button.cget('state'),'normal')

    def test_ui_protected_and_hidden_never_marked(self):
        app=CleanerUI.__new__(CleanerUI)
        app.root=self.root
        app.authorized=True
        app.busy=''
        app.settings=NS(protected={'-1002'},hidden=set(),language='ru')
        app.dialogs=self.rows
        app.diagnostics_window=self.win
        app._telegram_cooldown_until=0
        app._mark=lambda ids,automatic:self.calls.append(('real',ids,automatic))
        with patch('cleaner.ui.messagebox.askyesno', return_value=True), patch(
             'cleaner.ui.messagebox.showinfo') as info:
            self.assertFalse(app._diagnostics_mark_dialog('-1002'))
            self.assertEqual(self.calls,[])
            self.assertTrue(info.called)
            self.assertTrue(app._diagnostics_mark_dialog('-1001'))
        self.assertIn(('real',['-1001'],False),self.calls)
        self.assertEqual(app._diag_mark_pending_id,'-1001')
        self.assertTrue(self.win.processing)

    def test_after_mark_automatically_inspects_same_chat(self):
        app=CleanerUI.__new__(CleanerUI)
        app.root=self.root
        app.authorized=True
        app.busy=''
        app.settings=NS(language='ru')
        app.diagnostics_window=self.win
        self.win.show_result(self._result())
        self.win.set_processing(True)
        checks=[]
        app._diagnose_dialog=lambda ident:checks.append(ident)
        app._recheck_after_diag_mark('-1001')
        self.assertEqual(checks,['-1001'])
        self.assertIsNone(self.win.current_result)
        self.assertFalse(self.win.processing)
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')


if __name__ == '__main__':
    unittest.main()
