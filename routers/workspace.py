from datetime import datetime, timezone
import os, secrets, re
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Header, Request
from pydantic import BaseModel, EmailStr, Field
from typing import Literal, List
from database import get_collection
from permissions import require_owner, MODULES, effective_permissions

router=APIRouter(prefix='/api/admin/workspace',tags=['workspace'])
class PermissionUpdate(BaseModel):
    permissions:dict
class AlertRoute(BaseModel):
    enabled:bool=True
    owner_cc:bool=True
    active_module_members:bool=False
    recipients:List[EmailStr]=Field(default_factory=list,max_length=30)

@router.put('/members/{email}/permissions')
async def update_permissions(email:str,payload:PermissionUpdate,user=Depends(require_owner)):
    for module,values in payload.permissions.items():
        if module not in MODULES or not isinstance(values,dict): raise HTTPException(422,'Unknown permission module')
        for action,value in values.items():
            if action in ['allowed_categories','allowed_section_ids']:
                if not isinstance(value,list) or any(not isinstance(v,str) for v in value): raise HTTPException(422,'Permission scope must be a list of strings')
            elif action not in MODULES[module] or not isinstance(value,bool): raise HTTPException(422,'Invalid permission action')
    col=get_collection('team_members'); member=await col.find_one({'_id':email.lower()})
    if not member: raise HTTPException(404,'Team member not found')
    await col.update_one({'_id':email.lower()},{'$set':{'permissions':payload.permissions}})
    await get_collection('audit_events').insert_one({'action':'permissions_updated','actor':user['email'],'member':email,'at':datetime.now(timezone.utc)})
    return {'saved':True}
@router.get('/alerts')
async def get_alerts(user=Depends(require_owner)):
    from notifications import EVENT_MODULE
    routes=[]
    for event in EVENT_MODULE:
        route=await get_collection('alert_routing').find_one({'_id':event}) or {'_id':event,'enabled':True,'owner_cc':True,'active_module_members':event in ['new_candidate','candidate_updated'],'recipients':[]}
        route['event']=route.pop('_id'); routes.append(route)
    return {'routes':routes,'delivery_webhook_configured':bool(os.getenv('MAIL_WEBHOOK_SECRET')),'vault_configured':bool(os.getenv('VAULT_MASTER_KEY')),'inbound_webhook_url':'/api/admin/workspace/mail/inbound','delivery_webhook_url':'/api/admin/workspace/mail/events'}
@router.put('/alerts/{event}')
async def save_alerts(event:str,payload:AlertRoute,user=Depends(require_owner)):
    from notifications import EVENT_MODULE
    if event not in EVENT_MODULE: raise HTTPException(404,'Unknown event')
    await get_collection('alert_routing').update_one({'_id':event},{'$set':payload.model_dump(mode='json')},upsert=True)
    return {'saved':True}
@router.get('/mail-log')
async def mail_log(user=Depends(require_owner)):
    result=[]
    async for d in get_collection('mail_log').find({}).sort('created_at',-1).limit(100):
        d['id']=str(d.pop('_id')); result.append(d)
    return result

@router.post('/mail-log/{mail_id}/retry')
async def retry_failed_email(mail_id:str,user=Depends(require_owner)):
    if not ObjectId.is_valid(mail_id): raise HTTPException(400,'Invalid message ID')
    mail=await get_collection('mail_log').find_one({'_id':ObjectId(mail_id)})
    if not mail: raise HTTPException(404,'Notification not found')
    if mail.get('status')!='failed': raise HTTPException(409,'Only confirmed failures can be retried. Check uncertain sends with the mail provider first.')
    event=await get_collection('notification_events').find_one({'_id':ObjectId(mail['event_id'])})
    if not event: raise HTTPException(404,'Original notification event not found')
    await get_collection('mail_log').update_one({'_id':mail['_id'],'status':'failed'},{'$set':{'status':'retry_requested'}})
    await get_collection('notification_events').update_one({'_id':event['_id']},{'$set':{'status':'queued'}})
    return {'queued':True}


async def webhook_auth(request:Request):
    secret=os.getenv('MAIL_WEBHOOK_SECRET','')
    supplied=request.headers.get('x-webhook-secret','')
    authorization=request.headers.get('authorization','')
    if authorization.startswith('Bearer '): supplied=authorization[7:]
    if not secret or not secrets.compare_digest(secret,supplied): raise HTTPException(401,'Invalid webhook authentication')

@router.post('/mail/events',dependencies=[Depends(webhook_auth)])
async def delivery_event(request:Request):
    payload=await request.json(); events=payload if isinstance(payload,list) else [payload]
    statuses={'delivered':'delivered','hard_bounce':'bounced','soft_bounce':'deferred','blocked':'blocked','spam':'spam','invalid_email':'failed','deferred':'deferred','opened':'opened','click':'clicked','request':'accepted'}
    for event in events[:100]:
        status=statuses.get(event.get('event'))
        message_id=event.get('message-id') or event.get('messageId')
        custom=str(event.get('X-Mailin-custom') or event.get('X-Mailin-Custom') or '')
        match=re.search(r'workspace_id:([a-f0-9]{32})',custom)
        correlation=match.group(1) if match else None
        if not status or not (message_id or correlation): continue
        for name in ['lead_messages','mail_log']:
            query={'provider_message_id':message_id} if message_id else {'correlation_id':correlation}
            doc=await get_collection(name).find_one(query)
            if not doc and correlation: doc=await get_collection(name).find_one({'correlation_id':correlation})
            if not doc: continue
            # Do not regress a final receipt because an earlier event arrived late.
            update={'delivery_event':event.get('event'),'delivery_updated_at':datetime.now(timezone.utc)}
            if message_id: update['provider_message_id']=message_id
            if status!='accepted' or doc.get('status') in ['sending','accepted']: update['status']=status
            await get_collection(name).update_one({'_id':doc['_id']},{'$set':update,'$addToSet':{'provider_events':{'event':event.get('event'),'timestamp':str(event.get('ts_event') or event.get('date') or '')}}})
    return {'received':True}

@router.post('/mail/inbound',dependencies=[Depends(webhook_auth)])
async def incoming_mail(request:Request):
    payload=await request.json()
    # Accept native Brevo inbound structure or the documented normalized relay shape.
    items=payload.get('items') or [payload]
    received=0
    for item in items[:20]:
        sender=item.get('From',{}); sender=sender.get('Address','') if isinstance(sender,dict) else sender
        email=str(item.get('from_email') or sender).lower().strip()
        subject=str(item.get('subject') or item.get('Subject') or '')[:300]
        body=str(item.get('text') or item.get('ExtractedMarkdownMessage') or item.get('RawTextBody') or '')[:10000]
        message_id=str(item.get('message_id') or item.get('MessageId') or '')[:500]
        if not email or not body or not message_id: continue
        if await get_collection('lead_messages').find_one({'inbound_message_id':message_id}): continue
        in_reply_to=item.get('InReplyTo') or item.get('in_reply_to')
        parent=await get_collection('lead_messages').find_one({'provider_message_id':in_reply_to}) if in_reply_to else None
        lead=None
        if parent and ObjectId.is_valid(parent.get('lead_id','')):
            lead=await get_collection('contact_submissions').find_one({'_id':ObjectId(parent['lead_id']),'email':email})
        if not lead: lead=await get_collection('contact_submissions').find_one({'email':email},sort=[('submitted_at',-1)])
        if not lead:
            employee=await get_collection('employees').find_one({'email':email})
            if employee:
                from notifications import enqueue_event
                await enqueue_event('candidate_updated',{'summary':f'Employee email from {email}: {subject}\n{body}','url':'/admin/employees'})
            continue
        await get_collection('lead_messages').insert_one({'lead_id':str(lead['_id']),'sender':email,'subject':subject,'message':body,'direction':'inbound','inbound_message_id':message_id,'status':'received','created_at':datetime.now(timezone.utc)})
        from notifications import enqueue_event
        await enqueue_event('new_lead',{'summary':f'Reply from {lead["name"]}: {subject}','url':'/admin/contacts'})
        received+=1
    return {'received':received}
