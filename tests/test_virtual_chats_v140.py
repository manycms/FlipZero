"""Regression coverage for v1.4's virtual viewport and on-demand Telegram avatars."""
from __future__ import annotations

import asyncio
import queue
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cleaner.chat_list import VirtualChatList, filtered_dialogs, visible_range
from cleaner.config import Settings
from cleaner.service import TelegramWorker
from cleaner.ui import PALETTES


class ModelTests(unittest.TestCase):
    def test_visible_window_never_exceeds_viewport(self):
        self.assertEqual(list(visible_range(0, 310, 0)), [])
        self.assertLess(len(visible_range(52000, 390, 100000)), 12)
        self.assertEqual(visible_range(520, 100, 1000).start, 10)

    def test_search_protect_filter_preserves_safety(self):
        settings = Settings(selected={'1'}, protected={'2'})
        dialogs = [dict(id='1',name='A',kind='channel',unread=2),
                   dict(id='2',name='A2',kind='channel',unread=1),
                   dict(id='3',name='Person',kind='private',unread=3)]
        self.assertEqual(len(filtered_dialogs(dialogs, settings, '', 'all')), 2)
        self.assertEqual([d['id'] for d in filtered_dialogs(dialogs, settings,'A','selected')], ['1'])
        self.assertEqual([d['id'] for d in filtered_dialogs(dialogs, settings,'A','protected')], ['2'])
        self.assertEqual(settings.allowed_ids(dialogs), ['1'])


class RenderTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('900x550+10+10')
        self.selected = []
        self.protected = []
        self.table = VirtualChatList(self.root, PALETTES['light'],
                                     on_select=self.selected.append, on_protect=self.protected.append)
        self.table.pack(fill='both', expand=True)
        self.root.update()

    def tearDown(self):
        self.root.destroy()

    def test_ten_thousand_dialogs_do_not_create_ten_thousand_widgets(self):
        dialogs = [{'id': str(i), 'name': f'Channel {i}', 'kind': 'channel', 'unread': i}
                   for i in range(10000)]
        self.table.set_selected({'1'}, {'2'})
        self.table.set_rows(dialogs)
        self.root.update()
        self.assertLess(self.table.rendered_rows, 15)
        self.assertLess(len(self.table.canvas.find_all()), 220)
        self.assertEqual(len(self.table.winfo_children()), 2)  # header + body frame
        for _ in range(60):
            self.table._scroll_by(52)
        self.assertLess(len(self.table.canvas.find_all()), 220)
        self.assertGreater(self.table.offset, 0)
        self.table.set_offset(1e8)
        self.assertLessEqual(self.table.offset, 10000*52)
        self.assertLess(len(self.table.canvas.find_all()), 220)

    def test_aligned_checkbox_hitboxes_and_no_persistent_selection(self):
        self.table.set_selected(set(), set())
        self.table.set_rows([dict(id='42', name='Test',kind='group',unread=2)])
        self.root.update()
        c0, c1, *_ = self.table._columns(self.table.canvas.winfo_width())
        self.table._on_click(SimpleNamespace(x=c0,y=25))
        self.table._on_click(SimpleNamespace(x=c1,y=25))
        self.assertEqual(self.selected, ['42'])
        self.assertEqual(self.protected, ['42'])

    def test_dark_theme_can_render(self):
        self.table.destroy()
        self.table = VirtualChatList(self.root, PALETTES['dark'], on_select=self.selected.append,
                                     on_protect=self.protected.append, language='en')
        self.table.pack(fill='both', expand=True)
        self.table.set_selected({'42'}, set())
        self.table.set_rows([dict(id='42',name='Test',kind='channel',unread=0)])
        self.root.update()
        self.assertGreater(len(self.table.canvas.find_all()), 4)


class AvatarTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_and_cache_real_profile_blob(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = TelegramWorker.__new__(TelegramWorker)
            worker.events = queue.Queue()
            worker._avatar_account_id = None
            entity = SimpleNamespace(photo=object())
            worker.dialogs = {'-100': SimpleNamespace(entity=entity)}
            worker.client = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=765)),
                download_profile_photo=AsyncMock(return_value=b'\xff\xd8\xff\xe0test'))
            with patch('cleaner.service.data_dir', return_value=Path(tmp)):
                with patch('cleaner.service.asyncio.sleep', new_callable=AsyncMock):
                    await worker._op_fetch_avatars(['-100'])
                    photo_path = Path(tmp) / 'avatars' / '765' / '-100.jpg'
                    self.assertTrue(photo_path.exists())
                    ev = worker.events.get_nowait()
                    self.assertEqual(ev['kind'], 'avatar_ready')
                    self.assertEqual(ev['id'], '-100')
                    await worker._op_fetch_avatars(['-100'])
            worker.client.download_profile_photo.assert_awaited_once()

    async def test_no_photo_creates_negative_cache_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = TelegramWorker.__new__(TelegramWorker)
            worker.events = queue.Queue()
            worker._avatar_account_id = '222'
            worker.dialogs = {'9': SimpleNamespace(entity=SimpleNamespace(photo=None))}
            worker.client = SimpleNamespace(download_profile_photo=AsyncMock())
            with patch('cleaner.service.data_dir', return_value=Path(tmp)):
                await worker._op_fetch_avatars(['9'])
                self.assertTrue((Path(tmp)/'avatars'/'222'/'9.none').is_file())
            worker.client.download_profile_photo.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
