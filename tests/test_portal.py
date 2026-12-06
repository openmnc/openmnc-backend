import unittest
from unittest.mock import AsyncMock, patch
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers import careers, blogs
from auth import require_editor, require_author, get_current_user, create_access_token
from cache import set_cached, get_cached, invalidate_cache

class Cursor:
    def __init__(self, docs): self.docs = docs
    def sort(self, *a): return self
    def __aiter__(self):
        async def gen():
            for doc in self.docs: yield dict(doc)
        return gen()

class PortalTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(careers.router); app.include_router(blogs.router)
        app.dependency_overrides[require_editor] = lambda: {'email': 'hr@example.com', 'role': 'editor'}
        app.dependency_overrides[require_author] = lambda: {'email': 'author@example.com', 'role': 'author'}
        app.dependency_overrides[get_current_user] = lambda: {'email':'owner@example.com','role':'admin','is_owner':True}
        self.notify_patch=patch('notifications.enqueue_event',new=AsyncMock()); self.notify_patch.start()
        self.client = TestClient(app)
        self.col = AsyncMock()
        self.patch = patch.object(careers, 'get_collection', return_value=self.col)
        self.patch.start()
        self.id = str(ObjectId())
        self.now = datetime.now(timezone.utc)
        invalidate_cache()
    def tearDown(self): self.patch.stop(); self.notify_patch.stop()
    def test_email_alone_cannot_track(self):
        r=self.client.get('/api/careers/track/my-applications', params={'email':'a@example.com'})
        self.assertEqual(r.status_code,401)
    def test_candidate_email_otp_opens_tracker_without_private_code(self):
        self.col.find_one.side_effect=[{'candidate_email':'a@example.com','candidate_name':'Test Person'},None]
        with patch('secrets.randbelow',return_value=123456), patch('email_service.send_otp_email',new=AsyncMock()) as sender:
            request=self.client.post('/api/careers/track/request-otp',json={'email':'A@example.com'})
        self.assertEqual(request.status_code,200,request.text)
        sender.assert_awaited_once_with('a@example.com','223456','Test Person','candidate')
        stored=self.col.update_one.call_args.args[1]['$set']
        self.assertNotIn('223456',str(stored))
        self.col.find_one.side_effect=None
        self.col.find_one.return_value=stored
        verified=self.client.post('/api/careers/track/verify-otp',json={'email':'a@example.com','otp':'223456'})
        self.assertEqual(verified.status_code,200,verified.text)
        self.col.find=lambda query: Cursor([{'_id':ObjectId(self.id),'job_title':'Engineer','status':'Applied','applied_at':self.now}])
        result=self.client.get('/api/careers/track/my-applications',params={'email':'a@example.com'},headers={'X-Candidate-Session':verified.json()['session_token']})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()[0]['status'],'Applied')
        wrong=self.client.get('/api/careers/track/my-applications',params={'email':'other@example.com'},headers={'X-Candidate-Session':verified.json()['session_token']})
        self.assertEqual(wrong.status_code,401)
    def test_resume_preview_uses_authorized_asset_download_and_inline_pdf(self):
        from unittest.mock import MagicMock
        self.col.find_one.side_effect=[{'_id':ObjectId(self.id),'resume_file_url':'https://res.cloudinary.com/example/raw/upload/resume.pdf'}, {'_id':ObjectId(),'asset_id':'asset-123','filename':'resume.pdf','purpose':'resume'}]
        class CloudinaryClient:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def get(self,url,params):
                assert url.startswith('https://api.cloudinary.com/')
                assert params['asset_id']=='asset-123'
                return MagicMock(status_code=200,content=b'%PDF-1.4\n%%EOF')
        with patch.object(careers,'is_cloudinary_configured',return_value=True), patch('cloudinary.utils.api_sign_request',return_value='signed'), patch('httpx.AsyncClient',return_value=CloudinaryClient()):
            r=self.client.get(f'/api/careers/admin/applications/{self.id}/resume')
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.headers['content-type'],'application/pdf')
        self.assertTrue(r.headers['content-disposition'].startswith('inline;'))
        self.assertEqual(r.headers['cache-control'],'private, no-store')
    def test_tracker_omits_private_fields_and_requires_hash(self):
        doc={'_id':ObjectId(self.id),'job_title':'Engineer','status':'Applied','applied_at':self.now,'hr_internal_notes':'private','resume_file_url':'secret','tracking_hash':'secret'}
        self.col.find = lambda query: (self.assertEqual(set(query), {'candidate_email','tracking_hash'}) or Cursor([doc]))
        r=self.client.get('/api/careers/track/my-applications',params={'email':'a@example.com'},headers={'X-Tracking-Code':'x'*43})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['cache-control'],'no-store')
        self.assertNotIn('hr_internal_notes',r.json()[0]); self.assertNotIn('resume_file_url',r.json()[0]); self.assertNotIn('tracking_hash',r.json()[0])
    def test_invalid_fake_job_rejected(self):
        r=self.client.post('/api/careers/apply',json={'job_id':'demo-job','job_title':'Fake','candidate_name':'Test Person','candidate_email':'a@example.com','resume_google_drive_url':'https://drive.google.com/file/test'})
        self.assertEqual(r.status_code,400)
        self.col.insert_one.assert_not_awaited()
    def test_closed_job_rejected(self):
        self.col.find_one.return_value=None
        r=self.client.post('/api/careers/apply',json={'job_id':self.id,'job_title':'Fake','candidate_name':'Test Person','candidate_email':'a@example.com','resume_google_drive_url':'https://drive.google.com/file/test'})
        self.assertEqual(r.status_code,409)
    def test_submission_uses_saved_title_and_private_receipt(self):
        self.col.find_one.return_value={'_id':ObjectId(self.id),'title':'Saved title'}
        self.col.insert_one.return_value.inserted_id=ObjectId(self.id)
        with patch.object(careers,'append_candidate_to_google_sheet',new=AsyncMock()):
            r=self.client.post('/api/careers/apply',json={'job_id':self.id,'job_title':'Forged title','candidate_name':'Test Person','candidate_email':'A@example.com','resume_google_drive_url':'https://drive.google.com/file/test'})
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(set(r.json()),{'id','status','tracking_code'})
        saved=self.col.insert_one.call_args.args[0]
        self.assertEqual(saved['job_title'],'Saved title'); self.assertEqual(saved['candidate_email'],'a@example.com')
        self.assertNotEqual(saved['tracking_hash'],r.json()['tracking_code'])
        from notifications import enqueue_event
        events=[call.args for call in enqueue_event.await_args_list]
        self.assertTrue(any(event=='candidate_acknowledgement' and context['email']=='a@example.com' and 'Saved title' in context['summary'] and r.json()['tracking_code'] in context['summary'] for event,context in events))
        self.assertTrue(any(event=='new_candidate' and r.json()['id'] in context['url'] for event,context in events))
        self.assertTrue(any(event=='new_candidate_basic' and 'a@example.com' not in context['summary'] and context['url']=='/admin/careers' for event,context in events))
    def test_status_is_validated(self):
        r=self.client.put(f'/api/careers/admin/applications/{self.id}/status',json={'status':'fake-stage'})
        self.assertEqual(r.status_code,422)
    def test_status_history_has_actor_and_timestamp(self):
        self.col.find_one_and_update.return_value={'_id':ObjectId(self.id),'job_id':self.id,'job_title':'Role','candidate_name':'Test','candidate_email':'a@example.com','applied_at':self.now}
        r=self.client.put(f'/api/careers/admin/applications/{self.id}/status',json={'status':'Called','hr_internal_notes':'Reviewed'})
        self.assertEqual(r.status_code,200,r.text)
        log=self.col.find_one_and_update.call_args.args[1]['$push']['activity_log']
        self.assertEqual(log['by'],'owner@example.com'); self.assertEqual(log['status'],'Called'); self.assertIn('at',log)
    def test_delete_invalidates_public_jobs_cache(self):
        set_cached('careers:None:None',[{'title':'Old job'}])
        self.col.delete_one.return_value.deleted_count=1
        with patch.object(careers,'trigger_deploy_hook',new=AsyncMock()):
            r=self.client.delete('/api/careers/'+self.id)
        self.assertEqual(r.status_code,204); self.assertIsNone(get_cached('careers:None:None'))
    def test_drafts_are_not_public(self):
        col=AsyncMock(); col.find_one_and_update.return_value=None
        with patch.object(blogs,'get_collection',return_value=col): r=self.client.get('/api/blogs/draft-slug')
        self.assertEqual(r.status_code,404)
        self.assertTrue(col.find_one_and_update.call_args.args[0]['is_published'])
    def test_resume_does_not_fall_back_to_disk(self):
        with patch.object(careers,'is_cloudinary_configured',return_value=False):
            r=self.client.post('/api/careers/upload-resume',files={'file':('cv.pdf',b'%PDF-test','application/pdf')})
        self.assertEqual(r.status_code,503)

class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_token_stays_revoked_after_reactivation(self):
        col=AsyncMock(); col.find_one.return_value={'status':'active','role':'editor','token_version':2}
        with patch('database.get_collection',return_value=col), patch('routers.auth.get_effective_admin_info',new=AsyncMock(return_value=('owner@example.com',''))):
            with self.assertRaises(Exception) as error:
                await get_current_user(create_access_token({'sub':'hr@example.com','role':'editor','token_version':1}))
        self.assertEqual(error.exception.status_code,401)

if __name__ == '__main__': unittest.main()
