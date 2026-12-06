from datetime import datetime, date, timezone
from typing import Optional, Literal
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Response
from pydantic import BaseModel, EmailStr, Field, model_validator
from database import get_collection
from auth import get_current_user
from permissions import require_permission, require_owner, allowed
from vault import encrypt, decrypt, seal_json, open_json
import uuid

router=APIRouter(prefix='/api/employees',tags=['employees'])
def oid(value):
    if not ObjectId.is_valid(value): raise HTTPException(400,'Invalid employee ID')
    return ObjectId(value)
def now(): return datetime.now(timezone.utc)
class EmployeeInput(BaseModel):
    name:str=Field(min_length=2,max_length=100)
    email:EmailStr
    phone:str=''
    role_title:str=Field(min_length=2,max_length=150)
    department:str=''
    engagement:Literal['internship','full-time','part-time','contract']='internship'
    start_date:date
    end_date:Optional[date]=None
    date_of_birth:Optional[date]=None
    address:str=''
    emergency_contact:str=''
    photo_url:str=''
    work_mode:Literal['Remote','Hybrid','Onsite']='Remote'
    work_timings:str=''
    working_days:str=''
    leave_balance:float=Field(0,ge=0)
    compensation:str=''
    probation_terms:str=''
    conversion_terms:str=''
    bonus_policy:str=''
    status:Literal['onboarding','active','exited']='onboarding'
    @model_validator(mode='after')
    def dates(self):
        if self.end_date and self.end_date<self.start_date: raise ValueError('End date must follow joining date')
        if self.date_of_birth and self.date_of_birth>=date.today(): raise ValueError('Date of birth must be in the past')
        return self
class VaultInput(BaseModel):
    aadhaar:str=''
    pan:str=''
    bank_account:str=''
    ifsc:str=''
    credentials:str=''
class SelfProfile(BaseModel):
    phone:str=Field('',max_length=40)
    address:str=Field('',max_length=1000)
    emergency_contact:str=Field('',max_length=300)
    date_of_birth:Optional[date]=None
class RewardInput(BaseModel):
    type:Literal['cash','gift_card','physical_gift']
    amount:float=Field(0,ge=0)
    item:str=Field('',max_length=300)
    currency:str=Field('INR',max_length=10)
    reason:str=Field(min_length=3,max_length=2000)
    award_month:str=Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    eligibility:str=Field('',max_length=2000)
    claim_instructions:str=Field('',max_length=2000)
    voucher_code:str=Field('',max_length=500)
class RewardState(BaseModel):
    status:Literal['awarded','claimed','fulfilled','cancelled']
    note:str=Field('',max_length=2000)
class OnboardInput(BaseModel):
    start_date:date
    role_title:str=Field(min_length=2)
    engagement:Literal['internship','full-time','part-time','contract']='internship'

async def document_summary(employee_id):
    return [{ 'id':str(d['_id']),'kind':d['kind'],'filename':d['filename'],'uploaded_at':d['uploaded_at']} async for d in get_collection('employee_documents').find({'employee_id':employee_id},{'encrypted':0})]
async def serialize(doc,user):
    result={k:v for k,v in doc.items() if k not in ['_id','vault','vault_updated_at']}
    result['id']=str(doc['_id'])
    start=date.fromisoformat(doc['start_date']); end=date.fromisoformat(doc['end_date']) if doc.get('end_date') else date.today()
    result['tenure_days']=max(0,(end-start).days)
    # DOB and home address only belong in the employee's own profile or owner view.
    if not user.get('is_owner') and user['email']!=doc['email']:
        result.pop('date_of_birth',None); result.pop('address',None)
    result['documents']=await document_summary(result['id'])
    if not user.get('is_owner') and user['email']!=doc['email']:
        result['documents']=[{**d,'filename':'Received — owner access only'} for d in result['documents']]
    result['vault_saved']=bool(doc.get('vault')) if user.get('is_owner') else False
    return result
async def get_employee(employee_id):
    doc=await get_collection('employees').find_one({'_id':oid(employee_id)})
    if not doc: raise HTTPException(404,'Employee not found')
    return doc
async def audit(user,action,employee_id):
    await get_collection('audit_events').insert_one({'actor':user['email'],'action':action,'employee_id':employee_id,'at':now()})
async def can_read_self(employee_id,user):
    doc=await get_employee(employee_id)
    if user['email']!=doc['email'] and not allowed(user,'employees','view_basic'): raise HTTPException(403,'Access denied')
    return doc
async def check_activation(employee_id,payload):
    if payload.status=='exited' and not payload.end_date:
        raise HTTPException(409,'Set the employee end date before marking them exited.')
    if payload.status=='active':
        missing=[label for name,label in [('date_of_birth','date of birth'),('phone','phone'),('emergency_contact','emergency contact'),('work_timings','work timings'),('compensation','agreed compensation')] if not getattr(payload,name)]
        if missing: raise HTTPException(409,'Complete these fields before activation: '+', '.join(missing))
        if payload.start_date>date.today(): raise HTTPException(409,'The joining date has not arrived yet. Keep this record in onboarding.')
        docs=await document_summary(employee_id)
        kinds={d['kind'] for d in docs}
        if not {'identity_1','identity_2','offer_letter'}<=kinds:
            raise HTTPException(409,'Upload both identity documents and the offer letter before activation.')

@router.get('')
async def list_employees(user=Depends(require_permission('employees','view_basic'))):
    return [await serialize(d,user) async for d in get_collection('employees').find({}).sort('start_date',-1)]
@router.get('/me')
async def my_profile(user=Depends(get_current_user)):
    doc=await get_collection('employees').find_one({'email':user['email']})
    if not doc: raise HTTPException(404,'Your employee profile has not been created yet.')
    return await serialize(doc,user)
@router.post('/me/photo')
async def upload_my_photo(file:UploadFile=File(...),user=Depends(get_current_user)):
    doc=await get_collection('employees').find_one({'email':user['email']})
    if not doc: raise HTTPException(404,'Employee profile not found')
    if file.content_type not in ['image/jpeg','image/png','image/webp']: raise HTTPException(400,'Upload JPEG, PNG or WebP')
    content=await file.read(5*1024*1024+1)
    if not content or len(content)>5*1024*1024: raise HTTPException(400,'Photo must be under 5 MB')
    from cloudinary_service import upload_image_to_cloudinary
    try: result=await upload_image_to_cloudinary(content,file.filename,'openmnc_team')
    except Exception: raise HTTPException(503,'Photo upload failed. Please retry.')
    await get_collection('employees').update_one({'_id':doc['_id']},{'$set':{'photo_url':result['url'],'updated_at':now()}})
    return {'url':result['url']}

@router.put('/me')
async def update_my_profile(payload:SelfProfile,user=Depends(get_current_user)):
    data=payload.model_dump(mode='json')
    if data.get('date_of_birth') and date.fromisoformat(data['date_of_birth'])>=date.today(): raise HTTPException(422,'Invalid date of birth')
    doc=await get_collection('employees').find_one_and_update({'email':user['email']},{'$set':{**data,'updated_at':now()}},return_document=True)
    if not doc: raise HTTPException(404,'Employee profile not found')
    return await serialize(doc,user)
@router.post('',status_code=201)
async def create_employee(payload:EmployeeInput,user=Depends(require_permission('employees','edit'))):
    if payload.status!='onboarding': raise HTTPException(409,'Create an onboarding record first; then upload documents and activate it.')
    data=payload.model_dump(mode='json'); data['email']=str(payload.email).lower()
    if await get_collection('employees').find_one({'email':data['email']}): raise HTTPException(409,'An employee with this email already exists.')
    data.update(created_at=now(),updated_at=now(),history=[])
    try: result=await get_collection('employees').insert_one(data)
    except DuplicateKeyError: raise HTTPException(409,'An employee profile already exists for this email')
    return await serialize(await get_employee(str(result.inserted_id)),user)
@router.post('/from-application/{application_id}',status_code=201)
async def onboard(application_id:str,payload:OnboardInput,user=Depends(require_permission('candidates','onboard'))):
    candidate=await get_collection('job_applications').find_one({'_id':oid(application_id)})
    if not candidate: raise HTTPException(404,'Application not found')
    if candidate['status'] not in ['Offer','Joined']: raise HTTPException(409,'Move the candidate to Offer before onboarding.')
    existing=await get_collection('employees').find_one({'email':candidate['candidate_email']})
    if existing: raise HTTPException(409,'An employee profile already exists for this email.')
    data=EmployeeInput(name=candidate['candidate_name'],email=candidate['candidate_email'],phone=candidate.get('candidate_phone') or '',role_title=payload.role_title,start_date=payload.start_date,engagement=payload.engagement).model_dump(mode='json')
    data.update(application_id=application_id,created_at=now(),updated_at=now(),history=[])
    try: result=await get_collection('employees').insert_one(data)
    except DuplicateKeyError: raise HTTPException(409,'An employee profile already exists for this email')
    await get_collection('job_applications').update_one({'_id':oid(application_id)},{'$set':{'status':'Joined','employee_id':str(result.inserted_id)},'$push':{'activity_log':{'status':'Joined','by':user['email'],'at':now(),'note':'Employee onboarding profile created'}}})
    return await serialize(await get_employee(str(result.inserted_id)),user)
@router.put('/{employee_id}')
async def update_employee(employee_id:str,payload:EmployeeInput,user=Depends(require_permission('employees','edit'))):
    old=await get_employee(employee_id)
    if not user.get('is_owner'):
        payload=payload.model_copy(update={'date_of_birth':date.fromisoformat(old['date_of_birth']) if old.get('date_of_birth') else None,'address':old.get('address','')})
    await check_activation(employee_id,payload)
    data=payload.model_dump(mode='json'); data['email']=str(payload.email).lower()
    if not user.get('is_owner'):
        data['date_of_birth']=old.get('date_of_birth'); data['address']=old.get('address','')
    if data['email']!=old['email']: raise HTTPException(409,'Employee login email cannot be changed here.')
    update={'$set':{**data,'updated_at':now()}}
    if old.get('engagement')!=data['engagement'] or old.get('status')!=data['status']:
        update['$push']={'history':{'from':old.get('engagement'),'to':data['engagement'],'status':data['status'],'at':now(),'by':user['email'],'terms':data['conversion_terms']}}
    await get_collection('employees').update_one({'_id':oid(employee_id)},update)
    return await serialize(await get_employee(employee_id),user)
@router.put('/{employee_id}/vault')
async def save_vault(employee_id:str,payload:VaultInput,user=Depends(require_owner)):
    await get_employee(employee_id)
    value=seal_json(payload.model_dump(),employee_id)
    await get_collection('employees').update_one({'_id':oid(employee_id)},{'$set':{'vault':value,'vault_updated_at':now()}})
    await audit(user,'vault_updated',employee_id)
    return {'saved':True}
@router.post('/{employee_id}/vault/reveal')
async def reveal_vault(employee_id:str,user=Depends(require_owner)):
    doc=await get_employee(employee_id); await audit(user,'vault_revealed',employee_id)
    return open_json(doc['vault'],employee_id) if doc.get('vault') else {}
@router.post('/{employee_id}/documents/{kind}',status_code=201)
async def upload_document(employee_id:str,kind:str,file:UploadFile=File(...),user=Depends(get_current_user)):
    doc=await get_employee(employee_id)
    if kind not in ['identity_1','identity_2','offer_letter']: raise HTTPException(400,'Unsupported document category')
    is_self=user['email']==doc['email']
    if not user.get('is_owner') and not (is_self and kind.startswith('identity_')): raise HTTPException(403,'Only the owner can upload offer letters or manage another employee’s documents.')
    if kind=='offer_letter' and file.content_type!='application/pdf': raise HTTPException(400,'Offer letters must be uploaded as PDF')
    if file.content_type not in ['application/pdf','image/jpeg','image/png','image/webp']: raise HTTPException(400,'Upload PDF, JPEG, PNG or WebP')
    content=await file.read(5*1024*1024+1)
    if not content or len(content)>5*1024*1024: raise HTTPException(400,'Document must be between 1 byte and 5 MB')
    value=encrypt(content,employee_id+':'+kind)
    await get_collection('employee_documents').update_one({'employee_id':employee_id,'kind':kind},{'$set':{'filename':(file.filename or kind)[:200],'content_type':file.content_type,'encrypted':value,'uploaded_at':now()}},upsert=True)
    await audit(user,'document_uploaded:'+kind,employee_id)
    return {'saved':True,'documents':await document_summary(employee_id)}
@router.get('/{employee_id}/documents/{document_id}')
async def download_document(employee_id:str,document_id:str,user=Depends(require_owner)):
    await get_employee(employee_id)
    doc=await get_collection('employee_documents').find_one({'_id':oid(document_id),'employee_id':employee_id})
    if not doc: raise HTTPException(404,'Document not found')
    content=decrypt(doc['encrypted'],employee_id+':'+doc['kind']); await audit(user,'document_downloaded:'+doc['kind'],employee_id)
    return Response(content,media_type=doc['content_type'],headers={'Content-Disposition':'attachment; filename="employee-document"','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
@router.get('/{employee_id}/rewards')
async def list_rewards(employee_id:str,user=Depends(get_current_user)):
    doc=await can_read_self(employee_id,user); result=[]
    async for reward in get_collection('employee_rewards').find({'employee_id':employee_id}).sort('created_at',-1):
        reward['id']=str(reward.pop('_id'))
        encrypted=reward.pop('voucher_encrypted',None)
        if encrypted and (user.get('is_owner') or doc['email']==user['email']) and reward['status']!='cancelled': reward['voucher_code']=decrypt(encrypted,employee_id).decode()
        result.append(reward)
    return result
@router.post('/{employee_id}/rewards',status_code=201)
async def award_reward(employee_id:str,payload:RewardInput,user=Depends(require_permission('employees','manage_bonuses'))):
    doc=await get_employee(employee_id)
    if payload.type=='cash' and payload.amount<=0: raise HTTPException(422,'Cash bonus must have a positive amount')
    if payload.type!='cash' and not payload.item.strip(): raise HTTPException(422,'Describe the gift or gift card')
    data=payload.model_dump(); code=data.pop('voucher_code'); data.update(employee_id=employee_id,status='awarded',created_at=now(),awarded_by=user['email'],history=[])
    if code: data['voucher_encrypted']=encrypt(code.encode(),employee_id)
    result=await get_collection('employee_rewards').insert_one(data)
    from notifications import enqueue_event
    await enqueue_event('bonus_awarded',{'employee_email':doc['email'],'name':doc['name'],'summary':payload.reason,'url':'/admin/profile','entity_id':str(result.inserted_id)})
    return {'id':str(result.inserted_id),'saved':True}
@router.put('/{employee_id}/rewards/{reward_id}')
async def update_reward(employee_id:str,reward_id:str,payload:RewardState,user=Depends(get_current_user)):
    doc=await can_read_self(employee_id,user)
    reward=await get_collection('employee_rewards').find_one({'_id':oid(reward_id),'employee_id':employee_id})
    if not reward: raise HTTPException(404,'Reward not found')
    manager=allowed(user,'employees','manage_bonuses')
    if not manager and not (doc['email']==user['email'] and payload.status=='claimed' and reward['status']=='awarded'): raise HTTPException(403,'This reward action is not allowed')
    transitions={'awarded':['claimed','fulfilled','cancelled'],'claimed':['fulfilled','cancelled'],'fulfilled':[],'cancelled':[]}
    if payload.status not in transitions[reward['status']]: raise HTTPException(409,'Invalid reward status transition')
    await get_collection('employee_rewards').update_one({'_id':oid(reward_id),'status':reward['status']},{'$set':{'status':payload.status},'$push':{'history':{'status':payload.status,'note':payload.note,'by':user['email'],'at':now()}}})
    await audit(user,'reward_'+payload.status,employee_id)
    return {'saved':True}


@router.get('/{employee_id}/audit')
async def employee_audit(employee_id:str,user=Depends(require_owner)):
    await get_employee(employee_id)
    result=[]
    async for doc in get_collection('audit_events').find({'employee_id':employee_id}).sort('at',-1).limit(50):
        doc['id']=str(doc.pop('_id'));result.append(doc)
    return result
