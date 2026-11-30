"""v1.6.1: functional context actions, opt-in Telegram leaving, aligned progress."""
from __future__ import annotations

import asyncio
import sys
import tkinter as tk
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cleaner.chat_list import VirtualChatList
from cleaner.config import Settings
from cleaner.service import TelegramWorker
from cleaner.ui import CleanerUI, PALETTES
from cleaner.version import APP_VERSION


def dialog(kind: str, ident: int = 42):
    return SimpleNamespace(id=ident, name='Example', unread_count=3,
        is_user=(kind in ('bot','private')),
        is_group=(kind == 'group'),
        entity=SimpleNamespace(bot=(kind=='bot'), self=False, forum=False),
        input_entity=object(), dialog=None)


class VersionTests(unittest.TestCase):
    def test_release_version(self):
        self.assertRegex(APP_VERSION, r'^\d+\.\d+\.\d+$')
        from pathlib import Path
        changelog = (Path(__file__).resolve().parents[1] / 'CHANGELOG.md').read_text(encoding='utf-8')
        self.assertIn(f'## {APP_VERSION}', changelog)


class MenuTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as ex:
            self.skipTest(str(ex))
        self.root.geometry('850x520+25+25')
        self.hidden=[]
        self.left=[]
        self.table=VirtualChatList(self.root, PALETTES['light'],
           on_select=lambda v:None, on_protect=lambda v:None,
           on_hide=self.hidden.append, on_leave_dialog=self.left.append)
        self.table.pack(fill='both', expand=True)
        self.table.set_selected(set(), set())
        self.root.update()

    def tearDown(self):
        self.root.destroy()

    def show(self, kind, ident='42', *, hidden=False):
        self.table.hidden_ids={ident} if hidden else set()
        self.table.set_rows([dict(id=ident,name='Example',kind=kind,unread=3)])
        self.root.update()
        # tk_popup starts a native, modal Win32 menu loop. Calling it without
        # an actual mouse event inside automated tests can dispatch unrelated
        # queued events and even destroy the Tk root. Only stub OS presentation:
        # assert popup coordinates, while the real menu entries/callbacks remain
        # live Tk widgets and are invoked below.
        menu = self.table.context_menu
        x_root = self.table.canvas.winfo_rootx() + 280
        y_root = self.table.canvas.winfo_rooty() + 24
        with patch.object(menu, 'tk_popup') as popup, \
             patch.object(menu, 'grab_release') as release:
            self.table._on_context(SimpleNamespace(x=280, y=24,
                x_root=x_root, y_root=y_root))
            popup.assert_called_once_with(x_root, y_root)
            release.assert_called_once_with()
        self.root.update_idletasks()
        return menu

    def find(self, menu, phrase):
        return next(n for n in range(menu.index('end')+1)
                    if menu.type(n)=='command' and phrase in menu.entrycget(n,'label'))

    def test_menu_stays_alive_and_hide_command_fires(self):
        menu=self.show('channel')
        self.assertTrue(menu.winfo_exists())
        menu.invoke(self.find(menu, 'Скрыть в FlipZero'))
        self.assertEqual(self.hidden,['42'])
        self.assertEqual(len(self.table.winfo_children()),2)
        self.assertTrue(menu.winfo_exists())

    def test_restore_menu_command_fires(self):
        menu=self.show('bot', hidden=True)
        menu.invoke(self.find(menu, 'Вернуть в список'))
        self.assertEqual(self.hidden,['42'])

    def test_kind_specific_actions_and_reuse(self):
        expected={'channel':'Покинуть канал', 'group':'Покинуть группу',
                  'bot':'Остановить бота', 'private':'Удалить переписку'}
        for kind, phrase in expected.items():
            with self.subTest(kind=kind):
                menu=self.show(kind,ident={'channel':'1','group':'2','bot':'3','private':'4'}[kind])
                menu.invoke(self.find(menu,phrase))
        self.assertEqual(self.left,['1','2','3','4'])
        self.assertEqual(len(self.table.winfo_children()),2)


class LeaveConfirmTests(unittest.TestCase):
    def setUp(self):
        self.app=CleanerUI.__new__(CleanerUI)
        self.app.authorized=True
        self.app.busy=''
        self.app.settings=Settings()
        self.app.dialogs=[dict(id='42',name='Example',kind='bot',unread=3)]
        self.app._set_status=Mock()
        self.app._start=Mock(return_value=True)
        self.app.t=lambda ru,en:ru

    def test_cancel_is_no_op(self):
        with patch('cleaner.ui.messagebox.askyesno',return_value=False) as ask:
            self.app._leave_dialog('42')
        self.app._start.assert_not_called()
        self.assertIn('заблокирован',ask.call_args.args[1])
        self.assertEqual(ask.call_args.kwargs['default'],'no')

    def test_protected_dialog_requires_unprotect(self):
        self.app.settings.protected.add('42')
        with patch('cleaner.ui.messagebox.askyesno') as ask, patch('cleaner.ui.messagebox.showwarning') as warning:
            self.app._leave_dialog('42')
        warning.assert_called_once()
        ask.assert_not_called()
        self.app._start.assert_not_called()

    def test_accept_starts_worker_only_for_one_id(self):
        with patch('cleaner.ui.messagebox.askyesno',return_value=True):
            self.app._leave_dialog('42')
        self.app._start.assert_called_once_with('leave_dialog','42')

    def test_busy_does_not_ask_or_start(self):
        self.app.busy='mark_read'
        with patch('cleaner.ui.messagebox.askyesno') as ask:
            self.app._leave_dialog('42')
        ask.assert_not_called()
        self.app._start.assert_not_called()


class RemoteLeaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.worker=TelegramWorker.__new__(TelegramWorker)
        self.worker.dialogs={}
        self.worker.excluded_reasons={}
        self.worker._assert_not_cooled_down=Mock()
        # Import is dynamic; use a module fake to cover calls without live credentials.
        functions=types.SimpleNamespace(contacts=types.SimpleNamespace(BlockRequest=lambda id:('block',id)))
        self.mod=types.ModuleType('telethon')
        self.mod.functions=functions
        self.modules=patch.dict(sys.modules, {'telethon':self.mod})
        self.modules.start()

    def tearDown(self):
        self.modules.stop()

    async def run_one(self, kind):
        d=dialog(kind)
        self.worker.dialogs={'42':d}
        self.worker.excluded_reasons={'42':'stale'}
        client=SimpleNamespace(is_user_authorized=AsyncMock(return_value=True),
                               delete_dialog=AsyncMock(return_value=None))
        client.__call__=AsyncMock(return_value=None)
        # special method lookups do not use instance __call__, so wrap in class
        class CallableClient:
            is_user_authorized=client.is_user_authorized
            delete_dialog=client.delete_dialog
            __call__=client.__call__
        self.worker.client=CallableClient()
        result=await self.worker._op_leave_dialog('42')
        return result,client,d

    async def test_channels_groups_and_private_do_not_block(self):
        for kind in ('channel','group','private'):
            with self.subTest(kind=kind):
                result,client,d=await self.run_one(kind)
                self.assertTrue(result['removed'])
                self.assertFalse(result['blocked'])
                self.assertNotIn('42',self.worker.dialogs)
                client.__call__.assert_not_awaited()
                client.delete_dialog.assert_awaited_once_with(d.entity,revoke=False)

    async def test_bot_is_blocked_before_deletion(self):
        result,client,d=await self.run_one('bot')
        self.assertTrue(result['removed'])
        self.assertTrue(result['blocked'])
        client.__call__.assert_awaited_once_with(('block',d.input_entity))
        client.delete_dialog.assert_awaited_once_with(d.entity,revoke=False)

    async def test_bot_block_failure_must_not_delete(self):
        d=dialog('bot')
        self.worker.dialogs={'42':d}
        class Client:
            is_user_authorized=AsyncMock(return_value=True)
            delete_dialog=AsyncMock()
            async def __call__(self,request):
                raise RuntimeError('blocked denied')
        c=Client();self.worker.client=c
        with self.assertRaisesRegex(RuntimeError,'blocked denied'):
            await self.worker._op_leave_dialog('42')
        c.delete_dialog.assert_not_awaited()
        self.assertIn('42',self.worker.dialogs)

    async def test_bot_partial_failure_keeps_dialog(self):
        d=dialog('bot')
        self.worker.dialogs={'42':d}
        class Client:
            is_user_authorized=AsyncMock(return_value=True)
            delete_dialog=AsyncMock(side_effect=RuntimeError('failed'))
            async def __call__(self,request):
                return None
        self.worker.client=Client()
        result=await self.worker._op_leave_dialog('42')
        self.assertFalse(result['removed'])
        self.assertTrue(result['blocked'])
        self.assertIn('42',self.worker.dialogs)

    async def test_cannot_delete_own_saved_messages(self):
        d=dialog('private')
        d.entity.self=True
        self.worker.dialogs={'42':d}
        c=SimpleNamespace(is_user_authorized=AsyncMock(return_value=True),delete_dialog=AsyncMock())
        self.worker.client=c
        with self.assertRaisesRegex(ValueError,'Избранное'):
            await self.worker._op_leave_dialog('42')
        c.delete_dialog.assert_not_awaited()

    async def test_unknown_id_fails_before_requests(self):
        self.worker.client=SimpleNamespace(is_user_authorized=AsyncMock(return_value=True))
        with self.assertRaisesRegex(ValueError,'не найден'):
            await self.worker._op_leave_dialog('555')


if __name__=='__main__':unittest.main()

class LocalHidePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.app=CleanerUI.__new__(CleanerUI)
        self.app.busy=''
        self.app.settings=Settings(selected={'42'})
        self.app.chat_table=SimpleNamespace(hidden_ids=set())
        self.app.dialogs=[dict(id='42',name='Example',kind='channel',unread=2)]
        self.app._save_settings=Mock()
        self.app._populate_chats=Mock()
        self.app._set_status=Mock()
        self.app._log=Mock()
        self.app.t=lambda ru,en:ru

    def test_local_hide_and_restore_do_not_touch_telegram_worker(self):
        self.app._toggle_hidden_row('42')
        self.assertEqual(self.app.settings.hidden,{'42'})
        self.assertEqual(self.app.settings.selected,set())
        self.assertEqual(self.app.chat_table.hidden_ids,{'42'})
        self.app._toggle_hidden_row('42')
        self.assertEqual(self.app.settings.hidden,set())
        self.assertEqual(self.app.chat_table.hidden_ids,set())
        self.assertEqual(self.app._save_settings.call_count,2)


class ProgressLayoutTests(unittest.TestCase):
    def test_progress_right_edges_align_at_two_window_widths(self):
        for width in (970,1180):
            with self.subTest(width=width):
                try:
                    root=tk.Tk()
                except tk.TclError as ex:
                    self.skipTest(str(ex))
                try:
                    root.geometry(f'{width}x790+20+20')
                    app=CleanerUI.__new__(CleanerUI)
                    app.root=root
                    app.p=PALETTES['light']
                    app.settings=Settings(show_private=True, show_bots=True)
                    app.pages={}
                    app.page='chats'
                    app.body=tk.Frame(root,bg=app.p['bg'])
                    app.body.pack(fill='both',expand=True,padx=24,pady=20)
                    app.search_var=tk.StringVar()
                    app.filter_var=tk.StringVar(value='all')
                    app.dialogs=[]
                    app.last_chat_results={}
                    app.avatar_paths={}
                    app.visible_ids=[]
                    app._update_counters=lambda:None
                    app._build_chats()
                    app.pages['chats'].pack(fill='both',expand=True)
                    app.progress_group.pack(anchor='e',pady=(7,0))
                    app.progress.configure(maximum=20,value=20)
                    app.progress_var.set('Проверено: 20/20')
                    root.update()
                    label=app.progress_group.winfo_children()[0]
                    text_end=label.winfo_rootx()+label.winfo_width()
                    bar_end=app.progress.winfo_rootx()+app.progress.winfo_width()
                    button_end=app.manual_button.winfo_rootx()+app.manual_button.winfo_width()
                    self.assertEqual(text_end,bar_end)
                    self.assertEqual(bar_end,button_end)
                    self.assertEqual(app.progress.winfo_width(),190)
                finally:
                    root.destroy()

