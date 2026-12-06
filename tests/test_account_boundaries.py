import unittest
from unittest.mock import AsyncMock, patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from auth import create_access_token
from routers import auth
from pymongo.errors import DuplicateKeyError
class AccountBoundaryTests(unittest.TestCase):
 def setUp(self):
  app=FastAPI();app.include_router(auth.router);self.client=TestClient(app)
 def test_bootstrap_is_not_public(self):
  with patch.dict('os.environ',{'ADMIN_SETUP_SECRET':''}):r=self.client.post('/api/auth/setup-admin',json={'email':'attacker@example.com','password':'password123'})
  self.assertEqual(r.status_code,403)
 def test_employee_reset_never_changes_owner_credentials(self):
  team=AsyncMock();team.find_one.return_value={'status':'active'};settings=AsyncMock();used=AsyncMock()
  def col(name):return {'team_members':team,'site_settings':settings,'consumed_reset_tokens':used}[name]
  token=create_access_token({'sub':'employee@example.com','scope':'password_reset'})
  with patch.object(auth,'get_collection',side_effect=col),patch.object(auth,'get_effective_admin_info',new=AsyncMock(return_value=('owner@example.com','hash'))),patch.object(auth,'hash_password',return_value='new-hash'):
   r=self.client.post('/api/auth/reset-password',json={'reset_token':token,'new_password':'password123'})
  self.assertEqual(r.status_code,200,r.text);settings.update_one.assert_not_awaited();self.assertEqual(team.update_one.call_args.args[0],{'_id':'employee@example.com'});self.assertEqual(team.update_one.call_args.args[1]['$inc']['token_version'],1)
 def test_reset_token_cannot_be_reused(self):
  team=AsyncMock();team.find_one.return_value={'status':'active'};used=AsyncMock();used.insert_one.side_effect=DuplicateKeyError('already consumed')
  token=create_access_token({'sub':'employee@example.com','scope':'password_reset'})
  with patch.object(auth,'get_collection',side_effect=lambda name:used if name=='consumed_reset_tokens' else team),patch.object(auth,'get_effective_admin_info',new=AsyncMock(return_value=('owner@example.com','hash'))):r=self.client.post('/api/auth/reset-password',json={'reset_token':token,'new_password':'password123'})
  self.assertEqual(r.status_code,409);team.update_one.assert_not_awaited()
 def test_revoked_member_cannot_reset(self):
  col=AsyncMock();col.find_one.return_value={'status':'revoked'}
  token=create_access_token({'sub':'revoked@example.com','scope':'password_reset'})
  with patch.object(auth,'get_collection',return_value=col),patch.object(auth,'get_effective_admin_info',new=AsyncMock(return_value=('owner@example.com','hash'))):r=self.client.post('/api/auth/reset-password',json={'reset_token':token,'new_password':'password123'})
  self.assertEqual(r.status_code,403)
