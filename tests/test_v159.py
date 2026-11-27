"""FlipZero 1.5.9: squared scrollbar geometry and readable diagnostics action."""
import tkinter as tk
import unittest
from cleaner.log_view import PillScrollbar
from cleaner.chat_list import VirtualChatList
from cleaner.diagnostics_view import DiagnosticsWindow
from cleaner.ui import PALETTES


class SquareScrollTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('880x650+30+30')
        self.root.update()

    def tearDown(self):
        if hasattr(self,'root'):
            self.root.destroy()

    def test_shared_scrollbar_draws_only_rectangular_ends(self):
        for theme in ('light','dark'):
            scroll=PillScrollbar(self.root,PALETTES[theme],command=lambda *args:None)
            scroll.pack(side='left',fill='y')
            self.root.update()
            scroll.set(0.15,0.40)
            shapes=[scroll.type(item) for item in scroll.find_all()]
            self.assertEqual(shapes,['rectangle','rectangle'])
            thumb=scroll.coords(scroll.find_all()[1])
            self.assertEqual(thumb[0],4)
            self.assertEqual(thumb[2],13)
            self.assertGreater(thumb[3]-thumb[1],40)
            scroll.destroy()

    def test_main_chat_list_uses_same_flat_thumb(self):
        widget=VirtualChatList(self.root,PALETTES['light'],on_select=lambda *x:None,
                               on_protect=lambda *x:None)
        widget.pack(fill='both',expand=True)
        self.root.update()
        widget.set_selected(set(), set())
        widget.set_rows([{'id':str(i),'name':f'Chat {i}','kind':'channel','unread':i % 4}
                         for i in range(250)])
        self.root.update()
        widget.render()
        self.assertEqual([widget.scroll.type(item) for item in widget.scroll.find_all()],
                         ['rectangle','rectangle'])
        widget.destroy()


class DiagnosticButtonContrastTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.rows=[{'id':'100','name':'A','kind':'channel','unread':2}]
        self.win=DiagnosticsWindow(self.root,PALETTES['light'],language='ru',dialogs=self.rows,
                                   on_check=lambda *args:None,on_mark=lambda *args:None)
        self.win.select_dialog('100')
        self.win.update_idletasks()

    def tearDown(self):
        if hasattr(self,'win') and self.win.winfo_exists():
            self.win.destroy()
        if hasattr(self,'root'):
            self.root.destroy()

    def test_disabled_text_is_dark_against_light_surface(self):
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')
        self.assertEqual(self.win.mark_button.cget('bg'),'#DDE8F6')
        self.assertEqual(self.win.mark_button.cget('disabledforeground'),'#334E72')

    def test_enabled_text_is_white_and_disabled_reverts(self):
        self.win.show_result({'id':'100','name':'A','server_unread':2,'snapshot_unread':2,
                              'is_forum':False,'topic_details':[]})
        self.assertEqual(self.win.mark_button.cget('state'),'normal')
        self.assertEqual(self.win.mark_button.cget('fg'),'#FFFFFF')
        self.assertEqual(self.win.mark_button.cget('bg'),PALETTES['light']['primary'])
        self.win.set_processing(True)
        self.assertEqual(self.win.mark_button.cget('state'),'disabled')
        self.assertEqual(self.win.mark_button.cget('bg'),'#DDE8F6')
        self.assertEqual(self.win.mark_button.cget('disabledforeground'),'#334E72')


if __name__=='__main__':
    unittest.main()
