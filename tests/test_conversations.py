import unittest
from unittest.mock import AsyncMock, patch
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from auth import require_admin, get_current_user
from routers import conversations

class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.app=FastAPI(); self.app.include_router(conversations.router)
        self.app.dependency_overrides[get_current_user]=lambda:{'email':'owner@example.com','role':'admin','is_owner':True}
        self.client=TestClient(self.app); self.col=AsyncMock()
        self.col.find_one.return_value={'email':'lead@example.com','name':'<Lead>'}
        self.col.insert_one.return_value.inserted_id=ObjectId()
        self.path='/api/contact/'+str(ObjectId())+'/messages'
    def test_provider_acceptance_is_not_delivery(self):
        send=AsyncMock(return_value={'status':'sent','provider':'brevo_smtp'})
        with patch.object(conversations,'get_collection',return_value=self.col),patch.object(conversations,'_send_email',send):
            r=self.client.post(self.path,json={'subject':'Project reply','message':'Hello <script>'})
        self.assertEqual(r.status_code,201)
        self.assertEqual(r.json()['status'],'accepted')
        self.assertIn('&lt;script&gt;',send.call_args.args[2])
        self.col.insert_one.assert_awaited_once(); self.col.update_one.assert_awaited_once()
    def test_mock_provider_never_means_success(self):
        with patch.object(conversations,'get_collection',return_value=self.col),patch.object(conversations,'_send_email',new=AsyncMock(return_value={'status':'mock_delivered','provider':'console'})):
            r=self.client.post(self.path,json={'subject':'Project reply','message':'Hello'})
        self.assertEqual(r.json()['status'],'failed')
    def test_missing_lead_is_not_sent(self):
        self.col.find_one.return_value=None
        with patch.object(conversations,'get_collection',return_value=self.col),patch.object(conversations,'_send_email',new=AsyncMock()) as send:
            r=self.client.post(self.path,json={'subject':'Project reply','message':'Hello'})
        self.assertEqual(r.status_code,404); send.assert_not_awaited()
    def test_authentication_required(self):
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.post(self.path,json={'subject':'Project reply','message':'Hello'}).status_code,401)
