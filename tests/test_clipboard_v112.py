"""Regression tests for Russian keyboard layout and focusless input styling."""
import tkinter as tk
import unittest
from types import SimpleNamespace

from cleaner.clipboard import shortcut_action
from cleaner.ui import CleanerUI, PALETTES


class KeyboardLayoutTests(unittest.TestCase):
    def test_windows_russian_layout_ctrl_v_uses_physical_v_key(self):
        self.assertEqual(shortcut_action("Cyrillic_em", 86, 0x4, "win32"), "paste")
        self.assertEqual(shortcut_action("Cyrillic_em", 86, 0x5, "win32"), "paste")
        self.assertEqual(shortcut_action("Cyrillic_ef", 65, 0x4, "win32"), "select_all")
        self.assertEqual(shortcut_action("Cyrillic_es", 67, 0x4, "win32"), "copy")
        self.assertEqual(shortcut_action("Cyrillic_che", 88, 0x4, "win32"), "cut")

    def test_shortcuts_work_on_non_windows_layouts_as_well(self):
        self.assertEqual(shortcut_action("Cyrillic_em", 55, 0x4, "linux"), "paste")
        self.assertEqual(shortcut_action("v", 55, 0x4, "linux"), "paste")
        self.assertEqual(shortcut_action("Insert", 0, 0x1, "linux"), "paste")
        self.assertIsNone(shortcut_action("Cyrillic_em", 86, 0x0, "win32"))
        self.assertIsNone(shortcut_action("z", 90, 0x4, "win32"))


class LoginStyleTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Requires a display: {exc}")
        self.root.geometry("1180x790")
        self.ui = object.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.p = PALETTES["light"]
        self.ui.settings = SimpleNamespace(language="ru")
        self.ui.status_var = tk.StringVar()
        self.ui.body = tk.Frame(self.root)
        self.ui.body.pack(fill="both", expand=True)
        self.ui.pages = {}
        self.ui.login_stage = 0
        self.ui.api_id_var = tk.StringVar()
        self.ui.api_hash_var = tk.StringVar()
        self.ui._build_welcome()
        self.ui.pages["welcome"].pack(fill="both", expand=True)
        self.root.update()

    def tearDown(self):
        if hasattr(self, "root"):
            self.root.destroy()

    def test_connection_card_and_inputs_have_no_focus_outline(self):
        page = self.ui.pages["welcome"]
        card = next(w for w in page.winfo_children() if isinstance(w, tk.Frame))
        self.assertEqual(str(card.cget("highlightthickness")), "0")
        for entry in (self.ui.api_id_entry, self.ui.api_hash_entry):
            self.assertEqual(str(entry.cget("highlightthickness")), "0")
            self.assertEqual(entry.cget("relief"), "flat")
            self.assertTrue(getattr(entry, "_flipzero_keyboard_ready"))

    def test_russian_key_combo_inserts_and_does_not_duplicate(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("  12345678\n")
        self.root.update()
        entry = self.ui.api_id_entry
        entry.focus_force()
        # Xvfb does not map Cyrillic_em to a real X keyboard keysym.
        # Exercise the same GUI callback using the Windows VK_V key event.
        self.ui._keyboard_shortcut(SimpleNamespace(
            widget=entry, keysym="Cyrillic_em", keycode=86, state=0x4))
        self.root.update()
        self.assertEqual(self.ui.api_id_var.get(), "12345678")

    def test_api_hash_ctrl_a_then_paste_over_selection(self):
        self.ui.api_hash_var.set("old")
        self.root.clipboard_clear()
        self.root.clipboard_append("12345678abcdef12345678abcdef123456")
        self.root.update()
        entry = self.ui.api_hash_entry
        entry.focus_force()
        # On Windows, Tk.event_generate does not reliably dispatch synthetic
        # Control-key events to the focused widget. Test the application's
        # registered key handler with real Windows virtual-key codes instead.
        self.assertEqual(self.ui._keyboard_shortcut(SimpleNamespace(
            widget=entry, keysym="a", keycode=65, state=0x4)), "break")
        self.assertTrue(entry.selection_present())
        self.assertEqual(self.ui._keyboard_shortcut(SimpleNamespace(
            widget=entry, keysym="v", keycode=86, state=0x4)), "break")
        self.assertEqual(self.ui.api_hash_var.get(), "12345678abcdef12345678abcdef123456")


if __name__ == "__main__":
    unittest.main()
