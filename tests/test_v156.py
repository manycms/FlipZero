"""1.5.6: forum topics and non-alarmist journal, using fake MTProto."""
import queue
import sys
import types
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import patch

from cleaner.forum_topics import topic_summary, overview, page_offset, is_forum
from cleaner.log_view import categorize
from cleaner.service import TelegramWorker


class Peer:
    def __init__(self, ident): self.ident = ident


class GetPeerDialogsRequest:
    def __init__(self, peers): self.peers = peers


class InputDialogPeer:
    def __init__(self, peer): self.peer = peer


class GetForumTopicsRequest:
    def __init__(self, peer, offset_date, offset_id, offset_topic, limit):
        self.peer = peer
        self.offset_date = offset_date
        self.offset_id = offset_id
        self.offset_topic = offset_topic
        self.limit = limit


class ReadDiscussionRequest:
    def __init__(self, peer, msg_id, read_max_id):
        self.peer = peer
        self.msg_id = msg_id
        self.read_max_id = read_max_id


class FakeClient:
    def __init__(self, forum=True):
        self.forum = forum
        self.calls = []
        self.topics = [NS(id=1, title='Общая', unread_count=0, top_message=20, read_inbox_max_id=20, date=0),
                       NS(id=45, title='Новости', unread_count=8, top_message=120, read_inbox_max_id=100, date=0),
                       NS(id=75, title='Работа', unread_count=3, top_message=180, read_inbox_max_id=160, date=0)]

    async def is_user_authorized(self): return True

    async def __call__(self, req):
        self.calls.append(type(req).__name__)
        if isinstance(req, GetForumTopicsRequest):
            return NS(topics=self.topics, count=len(self.topics), messages=[])
        if isinstance(req, GetPeerDialogsRequest):
            return NS(dialogs=[NS(peer=Peer(-1001), unread_count=0, unread_mark=False)])
        if isinstance(req, ReadDiscussionRequest):
            for t in self.topics:
                if t.id == req.msg_id:
                    t.unread_count = 0
                    t.read_inbox_max_id = req.read_max_id
            return True
        raise AssertionError('Unexpected request '+type(req).__name__)

    async def send_read_acknowledge(self, entity, max_id=0):
        raise AssertionError('Forum topics must be handled with ReadDiscussion, not whole-dialog ack')


class ForumTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake = FakeClient()
        d = NS(id=-1001, name='Forum test', entity=NS(forum=True), input_entity=Peer(-1001),
               unread_count=0, is_user=False, is_group=True, dialog=NS(unread_mark=False))
        self.worker = TelegramWorker.__new__(TelegramWorker)
        self.worker.client = self.fake
        self.worker.dialogs = {'-1001': d}
        self.worker.events = queue.Queue()
        self.worker._cooldown_until = 0.0
        self.worker.excluded_reasons = {}
        fake_telethon=types.ModuleType('telethon')
        fake_telethon.__path__=[]
        fake_telethon.functions=NS(messages=NS(GetPeerDialogsRequest=GetPeerDialogsRequest,
             GetForumTopicsRequest=GetForumTopicsRequest, ReadDiscussionRequest=ReadDiscussionRequest))
        fake_telethon.types=NS(InputDialogPeer=InputDialogPeer)
        fake_telethon.utils=NS(get_peer_id=lambda peer: peer.ident)
        errors=types.ModuleType('telethon.errors')
        errors.FloodWaitError=type('FloodWaitError',(Exception,),{})
        self.patch=patch.dict(sys.modules, {'telethon':fake_telethon, 'telethon.errors':errors})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    async def test_read_unread_topics_individually_and_verify(self):
        with patch('cleaner.service.asyncio.sleep', return_value=None):
            result=await self.worker._op_mark_read(['-1001'])
        self.assertEqual(result['forum_checked'], 1)
        self.assertEqual(result['forum_topics_cleared'], 2)
        self.assertEqual(result['forum_topics_remaining'], 0)
        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['verified'], 1)
        self.assertEqual(result['already_read'], 0)
        self.assertEqual(result['remaining'], [])
        self.assertEqual(self.fake.calls.count('ReadDiscussionRequest'), 2)
        self.assertEqual(self.fake.calls.count('GetForumTopicsRequest'), 2)
        self.assertEqual(self.fake.calls.count('GetPeerDialogsRequest'), 2)

    async def test_topic_mark_not_confirmed_when_a_topic_stays_unread(self):
        async def no_update(_client, request):
            self.fake.calls.append(type(request).__name__)
            if isinstance(request, GetForumTopicsRequest):
                return NS(topics=self.fake.topics, count=len(self.fake.topics), messages=[])
            if isinstance(request, GetPeerDialogsRequest):
                return NS(dialogs=[NS(peer=Peer(-1001), unread_count=0, unread_mark=False)])
            if isinstance(request, ReadDiscussionRequest):
                return False
        self.fake.__call__ = no_update  # special methods use class lookup, patch class below
        with patch.object(FakeClient, '__call__', no_update), patch('cleaner.service.asyncio.sleep', return_value=None):
            result = await self.worker._op_mark_read(['-1001'])
        self.assertEqual(result['verified'], 0)
        self.assertEqual(result['forum_topics_remaining'], 2)
        self.assertEqual(result['outcomes']['-1001'], 'still_unread')

    async def test_topic_inspection_without_mutations(self):
        with patch('cleaner.service.asyncio.sleep', return_value=None):
            result=await self.worker._op_inspect_dialog('-1001')
        self.assertEqual(result['topic_overview']['unread_messages'],11)
        self.assertEqual(result['topic_overview']['unread_topics'],2)
        self.assertNotIn('ReadDiscussionRequest', self.fake.calls)

    def test_legacy_mismatch_is_no_longer_error(self):
        self.assertEqual(categorize({'mode':'error', 'message': 'Разница счётчиков перед обработкой: чат (0 -> 2)'}), 'sync')
        self.assertEqual(categorize({'mode':'error', 'message': 'Ошибка: соединение потеряно'}), 'error')

    def test_forum_topic_id_1_and_date_offsets(self):
        self.assertEqual(topic_summary(self.fake.topics[0])['id'], 1)
        self.assertEqual(overview([topic_summary(x) for x in self.fake.topics])['unread_messages'],11)
        d = datetime(2026, 11, 19, tzinfo=timezone.utc)
        self.assertEqual(page_offset(NS(top_message=180, id=75, date=0), [NS(id=180, date=d)]),
                         (int(d.timestamp()), 180, 75))
        self.assertTrue(is_forum(NS(entity=NS(forum=True))))


if __name__ == '__main__': unittest.main()
