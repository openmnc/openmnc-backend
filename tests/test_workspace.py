import unittest, os, base64
from unittest.mock import AsyncMock, patch
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from auth import get_current_user
from permissions import default_permissions, effective_permissions, allowed
from routers import employees, workspace, contact, careers, blogs
from vault import encrypt, decrypt
class Cursor:
 def __init__(self,items): self.items=items
 def sort(self,*a):return self
 def limit(self,*a):return self
 def __aiter__(self):
  async def gen():
   for item in self.items: yield dict(item)
  return gen()
class WorkspaceTests(unittest.TestCase):
 def setUp(self):
  self.app=FastAPI()
  for router in [employees.router,workspace.router,contact.router,careers.router,blogs.router]:self.app.include_router(router)
  self.user={'email':'hr@example.com','role':'hr_operations','is_owner':False,'permissions':default_permissions('hr_operations')}
  self.app.dependency_overrides[get_current_user]=lambda:self.user
  self.client=TestClient(self.app);self.id=str(ObjectId());self.now=datetime.now(timezone.utc)
  self.col=AsyncMock(); self.col.find=lambda *args,**kwargs:Cursor([])
  self.col.find_one.return_value={'_id':ObjectId(self.id),'email':'employee@example.com','name':'Employee','start_date':'2026-01-01','date_of_birth':'2000-01-01','address':'Private address','vault':'secret'}
  self.patch=patch.object(employees,'get_collection',return_value=self.col);self.patch.start()
  self.env=patch.dict(os.environ,{'VAULT_MASTER_KEY':base64.urlsafe_b64encode(b'k'*32).decode(),'MAIL_WEBHOOK_SECRET':'test-webhook'});self.env.start()
 def tearDown(self):self.patch.stop();self.env.stop()
 def owner(self):self.user={'email':'owner@example.com','role':'admin','is_owner':True}
 def test_hr_cannot_read_leads(self):self.assertEqual(self.client.get('/api/contact').status_code,403)
 def test_hr_cannot_reveal_vault(self):self.assertEqual(self.client.post(f'/api/employees/{self.id}/vault/reveal').status_code,403)
 def test_hr_cannot_download_id(self):self.assertEqual(self.client.get(f'/api/employees/{self.id}/documents/{self.id}').status_code,403)
 def test_hr_cannot_upload_someone_elses_id(self):
  r=self.client.post(f'/api/employees/{self.id}/documents/identity_1',files={'file':('id.pdf',b'PDF','application/pdf')});self.assertEqual(r.status_code,403)
 def test_owner_uploads_encrypted_document(self):
  self.owner();r=self.client.post(f'/api/employees/{self.id}/documents/identity_1',files={'file':('id.pdf',b'private document','application/pdf')})
  self.assertEqual(r.status_code,201,r.text);saved=self.col.update_one.call_args.args[1]['$set'];self.assertNotIn('private document',saved['encrypted']);self.assertEqual(decrypt(saved['encrypted'],self.id+':identity_1'),b'private document')
 def test_employee_can_upload_own_id_but_not_offer(self):
  self.user={'email':'employee@example.com','role':'employee','permissions':default_permissions('employee')}
  self.assertEqual(self.client.post(f'/api/employees/{self.id}/documents/identity_1',files={'file':('id.pdf',b'ID','application/pdf')}).status_code,201)
  self.assertEqual(self.client.post(f'/api/employees/{self.id}/documents/offer_letter',files={'file':('offer.pdf',b'ID','application/pdf')}).status_code,403)
 def test_profile_omits_private_fields_for_hr(self):
  self.col.find=lambda *args,**kwargs:Cursor([{'_id':ObjectId(self.id),'email':'employee@example.com','name':'Employee','start_date':'2026-01-01','date_of_birth':'2000-01-01','address':'Private','vault':'encrypted'}]) if args[0]=={} else Cursor([])
  r=self.client.get('/api/employees');self.assertEqual(r.status_code,200,r.text)
  for key in ['vault','date_of_birth','address']:self.assertNotIn(key,r.json()[0])
 def test_cannot_activate_without_documents(self):
  r=self.client.put(f'/api/employees/{self.id}',json={'name':'Employee','email':'employee@example.com','role_title':'Engineer','start_date':'2026-01-01','status':'active'});self.assertEqual(r.status_code,409)
 def test_hr_cannot_award_bonus_without_permission(self):
  r=self.client.post(f'/api/employees/{self.id}/rewards',json={'type':'cash','amount':100,'reason':'Great performance','award_month':'2026-12'});self.assertEqual(r.status_code,403)
 def test_owner_vault_roundtrip_is_audited(self):
  self.owner();r=self.client.put(f'/api/employees/{self.id}/vault',json={'pan':'PRIVATE-PAN'});self.assertEqual(r.status_code,200)
  encrypted=self.col.update_one.call_args.args[1]['$set']['vault'];self.col.find_one.return_value={'_id':ObjectId(self.id),'vault':encrypted}
  r=self.client.post(f'/api/employees/{self.id}/vault/reveal');self.assertEqual(r.json()['pan'],'PRIVATE-PAN');self.assertEqual(self.col.insert_one.await_count,2)
 def test_webhooks_require_authentication(self):
  self.assertEqual(self.client.post('/api/admin/workspace/mail/events',json={'event':'delivered'}).status_code,401)
  self.assertEqual(self.client.post('/api/admin/workspace/mail/inbound',json={}).status_code,401)
 def test_delivery_webhook_updates_matching_message(self):
  col=AsyncMock();col.find_one.return_value={'_id':ObjectId(self.id),'status':'accepted'}
  with patch.object(workspace,'get_collection',return_value=col):r=self.client.post('/api/admin/workspace/mail/events',headers={'X-Webhook-Secret':'test-webhook'},json={'event':'delivered','message-id':'provider-id','date':'2026-12-06'})
  self.assertEqual(r.status_code,200);self.assertEqual(col.update_one.call_args.args[1]['$set']['status'],'delivered')
 def test_smtp_receipt_uses_custom_correlation_header(self):
  col=AsyncMock();col.find_one.side_effect=lambda q: {'_id':ObjectId(self.id),'status':'accepted'} if 'correlation_id' in q else None
  with patch.object(workspace,'get_collection',return_value=col):r=self.client.post('/api/admin/workspace/mail/events',headers={'X-Webhook-Secret':'test-webhook'},json={'event':'delivered','message-id':'provider-rewritten-id','X-Mailin-custom':'workspace_id:'+'a'*32})
  self.assertEqual(r.status_code,200);update=col.update_one.call_args.args[1]['$set'];self.assertEqual(update['status'],'delivered');self.assertEqual(update['provider_message_id'],'provider-rewritten-id')
 def test_inbound_deduplicates_by_provider_id(self):
  col=AsyncMock();col.find_one.return_value={'_id':ObjectId(self.id)}
  with patch.object(workspace,'get_collection',return_value=col):r=self.client.post('/api/admin/workspace/mail/inbound',headers={'X-Webhook-Secret':'test-webhook'},json={'from_email':'lead@example.com','text':'Reply','message_id':'unique'})
  self.assertEqual(r.status_code,200);col.insert_one.assert_not_awaited()
 def test_employee_cannot_fulfil_own_reward(self):
  self.user={'email':'employee@example.com','role':'employee','permissions':default_permissions('employee')}
  self.col.find_one.side_effect=[{'_id':ObjectId(self.id),'email':'employee@example.com'},{'_id':ObjectId(self.id),'status':'awarded'}]
  r=self.client.put(f'/api/employees/{self.id}/rewards/{self.id}',json={'status':'fulfilled'});self.assertEqual(r.status_code,403)
 def test_encryption_binds_employee_context(self):
  value=encrypt(b'secret','employee-a')
  with self.assertRaises(Exception):decrypt(value,'employee-b')
 def test_saved_permissions_cannot_grant_vault(self):
  p=effective_permissions({'role':'admin','permissions':{'employees':{'view_vault':True}}});self.assertFalse(p['employees']['view_vault'])
 def test_author_cannot_publish(self):
  self.user={'email':'author@example.com','role':'author','permissions':default_permissions('author')}
  with patch.object(blogs,'get_collection',return_value=self.col):r=self.client.post('/api/blogs',json={'title':'New article','slug':'new-article','category':'Tech','excerpt':'Summary','content':'Body','is_published':True})
  self.assertEqual(r.status_code,403)
 def test_permission_scopes_reject_invalid_types(self):
  self.owner();r=self.client.put('/api/admin/workspace/members/hr@example.com/permissions',json={'permissions':{'leads':{'view':'true'}}});self.assertEqual(r.status_code,422)

class NotificationTests(unittest.IsolatedAsyncioTestCase):
 async def test_role_matched_alerts_and_configured_addresses(self):
  from notifications import recipients
  routes=AsyncMock();routes.find_one.return_value={'owner_cc':False,'active_module_members':False,'recipients':['external@example.com']}
  team=[{'_id':'hr@example.com','role':'hr_operations','status':'active'},{'_id':'sales@example.com','role':'sales','status':'active'},{'_id':'counselor@example.com','role':'counselor','status':'active'},{'_id':'editor@example.com','role':'editor','status':'active'}]
  members=AsyncMock();members.find=lambda *a:Cursor(team);members.find_one.side_effect=lambda q:next((m for m in team if m['_id']==q['_id']),None)
  def collection(name):return routes if name=='alert_routing' else members
  with patch('notifications.get_collection',side_effect=collection):
   self.assertEqual(set(await recipients('new_candidate',{})),{'hr@example.com','external@example.com'})
   self.assertEqual(set(await recipients('new_candidate_basic',{})),{'editor@example.com','external@example.com'})
   self.assertEqual(set(await recipients('new_lead',{})),{'sales@example.com','external@example.com',__import__('notifications').ADMIN_EMAIL.lower()})
   self.assertEqual(set(await recipients('new_career_guidance_lead',{})),{'counselor@example.com','external@example.com',__import__('notifications').ADMIN_EMAIL.lower()})
  self.assertEqual(await recipients('candidate_acknowledgement',{'email':'applicant@example.com'}),['applicant@example.com'])
 async def test_revoked_recipients_excluded(self):
  from notifications import recipients
  routes=AsyncMock();routes.find_one.return_value={'owner_cc':False,'active_module_members':True,'recipients':['revoked@example.com']}
  members=AsyncMock();members.find=lambda *a:Cursor([{'_id':'active@example.com','role':'hr_operations','status':'active'}]);members.find_one.side_effect=lambda q: {'status':'revoked'} if q['_id']=='revoked@example.com' else {'status':'active'}
  def collection(name):return routes if name=='alert_routing' else members
  with patch('notifications.get_collection',side_effect=collection):result=await recipients('new_candidate',{})
  self.assertEqual(result,['active@example.com'])
