"""v1.5.10: borderless progress and aligned latest-first activity journal."""
import tkinter as tk
import unittest
from cleaner.progress_view import FlatProgressBar
from cleaner.log_view import JournalPanel
from cleaner.ui import PALETTES


class FlatProgressTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('720x560+20+20')
        self.root.update_idletasks()

    def tearDown(self):
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_progress_has_no_extra_frame_shapes(self):
        for theme in ('light', 'dark'):
            bar = FlatProgressBar(self.root, PALETTES[theme], length=190)
            bar.pack()
            self.root.update()
            bar.configure(maximum=10, value=4)
            self.assertEqual([bar.type(i) for i in bar.find_all()], ['rectangle', 'rectangle'])
            self.assertEqual(bar.coords('track'), [0.0, 0.0, 190.0, 8.0])
            self.assertEqual(bar.coords('fill'), [0.0, 0.0, 76.0, 8.0])
            self.assertEqual(int(bar.cget('highlightthickness')), 0)
            self.assertEqual(int(bar.cget('bd')), 0)
            self.assertEqual(bar.itemcget('track', 'outline'), '')
            self.assertEqual(bar.itemcget('fill', 'outline'), '')
            bar.destroy()

    def test_progress_clamps_and_hides_empty_fill(self):
        bar = FlatProgressBar(self.root, PALETTES['light'])
        bar.pack()
        self.root.update()
        bar.configure(maximum=0, value=0)
        self.assertEqual(len(bar.find_all()), 1)
        bar.configure(maximum=5, value=20)
        self.assertEqual(bar.coords('fill')[2], 190)


class JournalAlignmentTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('740x560+20+20')
        self.panel = JournalPanel(self.root, PALETTES['light'])
        self.panel.pack(fill='both', expand=True)
        self.panel.set_entries([
            {'time':'2026-11-19T16:40:03', 'mode':'info', 'message':'Проверка темы группы'},
            {'time':'2026-11-19T16:41:03', 'mode':'manual', 'message':'Вручную: начата обработка'},
            {'time':'2026-11-19T16:41:31', 'mode':'info', 'message':'Результат: выбрано 1, запросов 1'},
        ])
        self.root.update()

    def tearDown(self):
        if hasattr(self, 'root'):
            self.root.destroy()

    def test_header_and_message_use_same_left_guide(self):
        text = self.panel.text
        header = text.bbox('1.0')
        message = text.bbox('2.0')
        third_header = text.bbox('4.0')
        third_message = text.bbox('5.0')
        self.assertIsNotNone(header)
        self.assertIsNotNone(message)
        self.assertEqual(header[0], message[0])
        self.assertEqual(third_header[0], third_message[0])
        self.assertEqual(header[0], third_header[0])
        self.assertFalse(text.get('1.0','end').startswith('  '))

    def test_dates_align_in_fixed_column(self):
        t = self.panel.text
        first = t.bbox('1.5')  # under the first date tab
        first_prefix = t.get('1.0', '1.end').split('\t')[0]
        second_prefix = t.get('4.0', '4.end').split('\t')[0]
        self.assertNotEqual(first_prefix, second_prefix)
        self.assertIn('111p', str(t.tag_cget('entry_header', 'tabs')))
        # tkinter may return an int on Windows/Tk 9 and a string on Tk 8.
        self.assertEqual(int(t.tag_cget('entry_message', 'lmargin1')), 17)
        self.assertLess(t.get('1.0','end').index('Результат:'), t.get('1.0','end').index('Вручную:'))


if __name__ == '__main__':
    unittest.main()
