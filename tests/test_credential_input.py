import tkinter as tk
import unittest
from types import SimpleNamespace

from cleaner.credential_input import paste_text, sanitize_credential
from cleaner.ui import CleanerUI, PALETTES


class NormalizeCredentialTests(unittest.TestCase):
    def test_api_values_copied_from_web_are_cleaned(self):
        self.assertEqual(sanitize_credential('  12345678\r\n'), '12345678')
        self.assertEqual(sanitize_credential(' 01ab\u200bcdef\ufeff '), '01abcdef')


class CredentialWidgetTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'No display available: {exc}')
        self.root.geometry('1050x400')
        self.ui = object.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.settings = SimpleNamespace(language='ru')
        self.ui.p = PALETTES['light']
        self.ui.status_var = tk.StringVar()
        self.box = tk.Frame(self.root)
        self.box.pack(fill='x')
        self.value = tk.StringVar()
        self.row, self.entry = self.ui._credential_field(self.box, self.value, secret=True)
        self.row.pack(fill='x')
        self.root.update()

    def tearDown(self):
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_explicit_paste_button_replaces_field(self):
        self.value.set('old')
        self.root.clipboard_clear()
        self.root.clipboard_append('  12345678  \n')
        self.root.update()
        self.row.winfo_children()[1].invoke()
        self.assertEqual(self.value.get(), '12345678')

    def test_ctrl_v_and_shift_insert(self):
        self.root.focus_force()
        self.entry.focus_force()
        self.root.clipboard_clear()
        self.root.clipboard_append('a1b2c3')
        self.root.update()
        # Native Windows Tk may discard synthesized KeyPress events. Exercise
        # the production shortcut handler, including Win32 VK_V and Shift+Ins.
        self.assertEqual(self.ui._keyboard_shortcut(SimpleNamespace(
            widget=self.entry, keysym='v', keycode=86, state=0x4)), 'break')
        self.assertEqual(self.value.get(), 'a1b2c3')
        self.assertEqual(self.ui._keyboard_shortcut(SimpleNamespace(
            widget=self.entry, keysym='Insert', keycode=45, state=0x1)), 'break')
        self.assertEqual(self.value.get(), 'a1b2c3a1b2c3')

    def test_right_click_context_menu_paste_and_toggle_hash(self):
        self.root.clipboard_clear()
        self.root.clipboard_append('abcd')
        self.root.update()
        self.entry._flipzero_context_menu.invoke(2)
        self.assertEqual(self.value.get(), 'abcd')
        self.assertTrue(self.entry.cget('show'))
        self.row.winfo_children()[2].invoke()
        self.assertEqual(self.entry.cget('show'), '')
        self.row.winfo_children()[2].invoke()
        self.assertTrue(self.entry.cget('show'))

    def test_empty_clipboard_does_not_crash(self):
        self.root.clipboard_clear()
        self.root.update()
        self.ui._paste_to_entry(self.entry)
        self.assertIn('Буфер обмена', self.ui.status_var.get())


if __name__ == '__main__':
    unittest.main()
