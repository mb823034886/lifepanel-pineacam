import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'native'), str(ROOT)]
import desktop
from family_bridge import FamilyBridge


class FamilyRequestTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = Path(tmp.name) / 'settings.json'
        demo = Path(tmp.name) / 'demo'
        demo.touch()
        settings.write_text(json.dumps({'url': 'http://localhost', 'token': 'fixture',
                                        'fallback_demo': True}))
        self.online = True
        self.posts = []
        self.agent_calls = []
        self.host = FamilyBridge({'owner_agent': 'owner', 'agents': {'mom': 'mom', 'dad': 'dad'}})
        self.host.gateway_request = self.gateway
        self.addCleanup(self.host.workers.shutdown)
        self.ready = Event()
        for target, value in [('SETTINGS', settings), ('FAMILY_DEMO', demo),
                              ('load_preferences', lambda: {'voice': 'zh'}),
                              ('demo_family_reply', lambda *args: 'demo reply')]:
            patcher = patch.object(desktop, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        transport = patch.object(desktop.FamilyLink, 'request', side_effect=self.bridge)
        transport.start()
        self.addCleanup(transport.stop)
        refresh = desktop.FamilyLink.refresh

        def refresh_and_signal(link):
            refresh(link)
            self.ready.set()

        health = patch.object(desktop.FamilyLink, 'refresh', refresh_and_signal)
        health.start()
        self.addCleanup(health.stop)
        self.family = desktop.FamilyLink()
        self.addCleanup(self.stop_family)
        self.assertTrue(self.ready.wait(3))

    def stop_family(self):
        self.family.active = False
        self.family.thread.join(3)
        self.assertFalse(self.family.thread.is_alive())

    def bridge(self, method, path, payload=None, **kwargs):
        if path == '/health':
            if not self.online:
                raise OSError('offline fixture')
            return self.host.health()
        if (method, path) == ('POST', '/jobs'):
            self.posts.append(payload.copy())
            return self.host.submit(payload['id'], payload['role'], payload['question'])
        if method == 'GET' and path.startswith('/jobs/'):
            return self.host.status(path.split('/')[-1])
        raise AssertionError((method, path))

    def gateway(self, path, payload=None, headers=None, timeout=None):
        if path == '/v1/models':
            return {'data': [{'id': 'openclaw/' + role} for role in ('owner', 'mom', 'dad')]}
        self.assertEqual(path, '/v1/chat/completions')
        agent = payload['model']
        question = payload['messages'][-1]['content']
        self.agent_calls.append((agent, question))
        role = agent.split('/')[-1]
        reply = question if role == 'owner' else role + ' ' + question
        return {'choices': [{'message': {'content': reply}}]}

    def test_joint_followup_after_separate_question(self):
        joint = self.family.submit('parents', 'Saturday?', wait=4)
        single = self.family.submit('mom', 'Sunday?', wait=4)
        replies = self.family.latest('parents')['members']
        self.assertEqual({r['question'] for r in replies.values()}, {'Saturday?'})
        self.assertEqual(set(replies), {'mom', 'dad'})
        for member, reply in replies.items():
            self.assertIn(member + ' Saturday?', reply['reply'])
            self.assertEqual(reply['request_id'], joint['request_id'])
        self.assertEqual(self.family.latest()['request_id'], single['request_id'])
        self.assertNotEqual(single['request_id'], joint['request_id'])
        self.family.submit('parents', 'Monday?', wait=4)
        self.assertEqual(self.family.latest(request_id=joint['request_id'])['members'], replies)
        self.assertFalse(self.family.latest(request_id='unknown')['ok'])

    def test_reconnection_submits_to_bridge_in_dedup_window(self):
        self.online = False
        self.family.refresh()
        sample = self.family.submit('parents', 'Saturday?', wait=4)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.agent_calls, [])
        self.online = True
        self.family.refresh()
        live = self.family.submit('parents', 'Saturday?', wait=4)
        self.assertCountEqual([job['role'] for job in self.posts], ['mom', 'dad'])
        recipients = [agent for agent, question in self.agent_calls if agent != 'openclaw/owner']
        self.assertCountEqual(recipients, ['openclaw/mom', 'openclaw/dad'])
        self.assertNotEqual(sample['request_id'], live['request_id'])
        for member, reply in live['members'].items():
            self.assertEqual(reply['source'], 'openclaw')
            self.assertEqual(sample['members'][member]['source'], 'demo')
            self.assertIn(member + ' Saturday?', reply['reply'])
        duplicate = self.family.submit('parents', 'Saturday?')
        self.assertEqual(duplicate['request_id'], live['request_id'])
        self.assertEqual(len(self.posts), 2)

    def test_reconnect_drops_pending_jobs_and_sends_only_new_question(self):
        started, release = Event(), Event()
        attempts = []

        def interrupted_transport(method, path, payload=None, **kwargs):
            if (method, path) == ('POST', '/jobs'):
                attempts.append(payload['id'])
                if len(attempts) == 1:
                    started.set()
                    if not release.wait(5):
                        raise AssertionError('test did not release the interrupted request')
                    raise OSError('connection lost before bridge accepted the request')
            return self.bridge(method, path, payload, **kwargs)

        with patch.object(self.family, 'request', side_effect=interrupted_transport):
            try:
                old = self.family.submit('mom', 'Saturday?')
                self.assertTrue(started.wait(3))
                queued = self.family.submit('dad', 'Saturday?')
                self.online = False
                self.family.refresh()
                self.online = True
                self.family.refresh()
                new = self.family.submit('mom', 'Saturday?')
            finally:
                release.set()
            result = self.family.submit('mom', 'Saturday?', wait=4)
            self.assertEqual(result['job_id'], new['job_id'])
            self.assertEqual(result['state'], 'done')
            self.assertNotEqual(new['job_id'], old['job_id'])
            self.assertEqual(attempts, [old['job_id'], new['job_id']])
            self.assertEqual([job['id'] for job in self.posts], [new['job_id']])
            for previous in (old, queued):
                member = next(iter(self.family.latest(request_id=previous['request_id'])['members'].values()))
                self.assertEqual(member['state'], 'failed')
