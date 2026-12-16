import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

import spam_guard
from routers import careers, contact

LEAD = {'name': 'Test Person', 'email': 'lead@example.com', 'phone': '+91 90000 00000',
        'service_interest': 'general-inquiry', 'lead_type': 'general', 'message': 'Hello there'}


class SpamGuardTests(unittest.TestCase):
    def setUp(self):
        spam_guard.reset_for_tests()
        app = FastAPI()
        app.include_router(contact.router); app.include_router(careers.router)
        self.client = TestClient(app)
        self.notify = patch('notifications.enqueue_event', new=AsyncMock()); self.notify.start()
        self.col = MagicMock()
        self.col.insert_one = AsyncMock(return_value=MagicMock(inserted_id=ObjectId()))
        self.col.find_one = AsyncMock(side_effect=self._find_one)
        self.saved = []
        self.col.insert_one.side_effect = self._insert
        self.p1 = patch.object(contact, 'get_collection', return_value=self.col); self.p1.start()
        self.p2 = patch.object(careers, 'get_collection', return_value=self.col); self.p2.start()
        self.p3 = patch.object(careers, 'append_candidate_to_google_sheet', new=AsyncMock()); self.p3.start()
        self.job_id = str(ObjectId())

    def tearDown(self):
        for p in (self.notify, self.p1, self.p2, self.p3): p.stop()
        spam_guard.reset_for_tests()

    async def _insert(self, doc):
        doc = dict(doc); doc['_id'] = ObjectId(); self.saved.append(doc)
        return MagicMock(inserted_id=doc['_id'])

    async def _find_one(self, query):
        if 'is_active' in query:
            return {'_id': ObjectId(self.job_id), 'title': 'Web Intern', 'is_active': True}
        return dict(self.saved[-1]) if self.saved else None

    def post_lead(self, **extra):
        return self.client.post('/api/contact', json={**LEAD, **extra}, headers={'X-Forwarded-For': '1.2.3.4'})

    def test_human_lead_with_guard_fields_is_saved_without_guard_fields(self):
        r = self.post_lead(omc_hp='', form_elapsed_ms=15000)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(self.saved), 1)
        self.assertNotIn('omc_hp', self.saved[0]); self.assertNotIn('form_elapsed_ms', self.saved[0])

    def test_old_page_without_guard_fields_still_works(self):
        self.assertEqual(self.post_lead().status_code, 201)
        self.assertEqual(len(self.saved), 1)

    def test_honeypot_lead_looks_successful_but_is_dropped(self):
        r = self.post_lead(omc_hp='http://spam.example', form_elapsed_ms=15000)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.saved, [])

    def test_too_fast_lead_is_refused_with_retry_message(self):
        r = self.post_lead(omc_hp='', form_elapsed_ms=400)
        self.assertEqual(r.status_code, 400)
        self.assertIn('submit again', r.json()['detail'])
        self.assertEqual(self.saved, [])

    def test_same_email_flood_is_rate_limited(self):
        codes = [self.client.post('/api/contact', json=LEAD, headers={'X-Forwarded-For': f'9.9.9.{i}'}).status_code for i in range(6)]
        self.assertEqual(codes[:4], [201] * 4)
        self.assertEqual(codes[4], 429)

    def test_same_ip_flood_is_rate_limited(self):
        codes = [self.client.post('/api/contact', json={**LEAD, 'email': f'p{i}@example.com'}, headers={'X-Forwarded-For': '5.5.5.5'}).status_code for i in range(14)]
        self.assertEqual(codes[:12], [201] * 12)
        self.assertEqual(codes[12], 429)

    def application(self, **extra):
        return {'job_id': self.job_id, 'job_title': 'Web Intern', 'candidate_name': 'Test Person',
                'candidate_email': 'cand@example.com', 'resume_google_drive_url': 'https://drive.google.com/file/test', **extra}

    def test_human_application_is_saved_without_guard_fields(self):
        r = self.client.post('/api/careers/apply', json=self.application(omc_hp='', form_elapsed_ms=40000))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(self.saved), 1)
        self.assertNotIn('omc_hp', self.saved[0]); self.assertNotIn('form_elapsed_ms', self.saved[0])

    def test_honeypot_application_is_dropped(self):
        r = self.client.post('/api/careers/apply', json=self.application(omc_hp='bot', form_elapsed_ms=40000))
        self.assertEqual(r.status_code, 201)
        self.assertIn('tracking_code', r.json())
        self.assertEqual(self.saved, [])

    def test_too_fast_application_is_refused(self):
        r = self.client.post('/api/careers/apply', json=self.application(omc_hp='', form_elapsed_ms=100))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.saved, [])

    def test_ip_header_preference(self):
        req = MagicMock(); req.headers = {'x-forwarded-for': '7.7.7.7, 10.0.0.1'}; req.client = None
        self.assertEqual(spam_guard.client_ip(req), '7.7.7.7')
        req.headers = {'true-client-ip': '8.8.8.8', 'x-forwarded-for': '7.7.7.7'}
        self.assertEqual(spam_guard.client_ip(req), '8.8.8.8')


if __name__ == '__main__':
    unittest.main()
