"""Durable email outbox with dispatch-time access checks."""
import asyncio, os, logging
from datetime import datetime, timezone, timedelta
from html import escape
from database import get_collection
from auth import ADMIN_EMAIL
from permissions import effective_permissions
from email_service import _send_email
log=logging.getLogger(__name__)
EVENT_MODULE={'new_lead':'leads','new_career_guidance_lead':'leads','new_candidate':'candidates','new_candidate_basic':'candidates','candidate_updated':'candidates','bonus_awarded':'employees'}
SELF_EVENTS={'lead_acknowledgement','candidate_acknowledgement'}
ROLE_RECIPIENTS={'new_lead':{'sales','admin'},'new_career_guidance_lead':{'counselor','admin'},'new_candidate':{'hr_operations','admin'},'new_candidate_basic':{'editor'},'candidate_updated':{'hr_operations','admin'}}

def branded_email(title,summary,url):
    origin=os.getenv('FRONTEND_URL','https://www.openmnc.com').rstrip('/')
    link=origin+url if url.startswith('/') else origin+'/admin'
    public=title.startswith(('We received','Thank you'))
    action='View your application' if title=='We received your application' else 'Visit OpenMNC' if public else 'Open workspace'
    return f'''<div style="background:#f4f3fb;padding:32px;font-family:Arial,sans-serif;color:#201d39"><div style="max-width:620px;margin:auto;background:white;border:1px solid #dedbea;border-radius:20px;overflow:hidden"><div style="padding:24px 32px;background:#201d39;color:white;font-size:20px;font-weight:bold">OpenMNC</div><div style="padding:32px"><h1 style="font-size:24px">{escape(title)}</h1><p style="line-height:1.8;white-space:pre-wrap;overflow-wrap:anywhere">{escape(summary)}</p><a href="{escape(link,quote=True)}" style="display:inline-block;background:#433bce;color:white;padding:14px 22px;border-radius:10px;text-decoration:none">{action}</a><p style="font-size:12px;color:#655f77;margin-top:28px">Reply to this email for assistance from the OpenMNC team.</p></div></div></div>'''

async def enqueue_event(event,context):
    await get_collection('notification_events').insert_one({'event':event,'context':context,'status':'queued','attempts':0,'created_at':datetime.now(timezone.utc)})

async def recipients(event,context):
    if event in SELF_EVENTS: return [context['email']]
    route=await get_collection('alert_routing').find_one({'_id':event}) or {}
    if route.get('enabled',True) is False:
        return [ADMIN_EMAIL.lower()] if event in ('new_lead','new_career_guidance_lead') else []
    requested=set(str(e).lower() for e in route.get('recipients',[]))
    result=set(requested)
    if event in ('new_lead','new_career_guidance_lead') or (event!='new_candidate_basic' and route.get('owner_cc',True)): result.add(ADMIN_EMAIL.lower())
    if event=='bonus_awarded': result.add(context['employee_email'].lower())
    async for member in get_collection('team_members').find({'status':'active'}):
        email=member['_id'].lower(); permissions=effective_permissions(member)
        module=EVENT_MODULE[event]
        enabled=permissions.get(module,{}).get('view_basic' if module=='employees' else 'view')
        role=member.get('role','').lower()
        role_match=role in ROLE_RECIPIENTS.get(event,set())
        broad_route=route.get('active_module_members',False) and event not in ('new_candidate','new_candidate_basic','candidate_updated')
        if enabled and (email in requested or role_match or broad_route): result.add(email)
    # A revoked account is excluded even if explicitly listed or also an employee.
    safe=[]
    for email in result:
        member=await get_collection('team_members').find_one({'_id':email})
        if member and member.get('status')!='active': continue
        if event=='bonus_awarded' and email==context.get('employee_email'):
            employee=await get_collection('employees').find_one({'email':email,'status':{'$ne':'exited'}})
            if not employee: continue
        safe.append(email)
    return safe

async def dispatch_event(doc):
    event=doc['event']; context=doc['context']; event_id=str(doc['_id'])
    titles={'new_lead':'New business inquiry','new_career_guidance_lead':'New career guidance inquiry','lead_acknowledgement':'We received your inquiry','new_candidate':'New career application','new_candidate_basic':'New hiring activity','candidate_acknowledgement':'We received your application','candidate_updated':'Candidate pipeline updated','bonus_awarded':'Your reward has been awarded'}
    for email in await recipients(event,context):
        key={'event_id':event_id,'recipient':email}
        previous=await get_collection('mail_log').find_one(key)
        if previous and previous.get('status')!='retry_requested': continue
        if previous:
            from types import SimpleNamespace
            inserted=SimpleNamespace(inserted_id=previous['_id'])
            await get_collection('mail_log').update_one({'_id':previous['_id']},{'$set':{'status':'sending'},'$inc':{'retry_count':1}})
        else:
            inserted=await get_collection('mail_log').insert_one({**key,'status':'sending','subject':titles[event],'created_at':datetime.now(timezone.utc)})
        try:
            result=await _send_email(email,titles[event],branded_email(titles[event],context['summary'],context['url']),context['summary'])
            state='accepted' if result.get('status')=='sent' else 'failed'
            update={'status':state,'provider':result.get('provider'),'provider_message_id':result.get('message_id'),'correlation_id':result.get('correlation_id'),'error':result.get('detail') if state=='failed' else None,'updated_at':datetime.now(timezone.utc)}
            log.info('Email event=%s recipient=%s provider=%s status=%s messageId=%s detail=%s',event,email,result.get('provider'),state,result.get('message_id'),result.get('detail'))
        except Exception as exc:
            log.exception('Email event=%s recipient=%s raised %s',event,email,exc)
            update={'status':'unknown','updated_at':datetime.now(timezone.utc)}
        await get_collection('mail_log').update_one({'_id':inserted.inserted_id},{'$set':update})
    await get_collection('notification_events').update_one({'_id':doc['_id']},{'$set':{'status':'processed','processed_at':datetime.now(timezone.utc)}})

async def notification_worker():
    while True:
        try:
            cutoff=datetime.now(timezone.utc)-timedelta(minutes=10)
            await get_collection('mail_log').update_many({'status':'sending','created_at':{'$lt':cutoff}},{'$set':{'status':'unknown'}})
            await get_collection('notification_events').update_many({'status':'processing','claimed_at':{'$lt':cutoff}},{'$set':{'status':'queued'}})
            doc=await get_collection('notification_events').find_one_and_update({'status':'queued'},{'$set':{'status':'processing','claimed_at':datetime.now(timezone.utc)},'$inc':{'attempts':1}},return_document=True)
            if doc: await dispatch_event(doc)
            else: await asyncio.sleep(4)
        except asyncio.CancelledError: raise
        except Exception:
            log.exception('Notification worker could not process event')
            if 'doc' in locals() and doc:
                await get_collection('notification_events').update_one({'_id':doc['_id']},{'$set':{'status':'queued' if doc.get('attempts',0)<3 else 'failed'}})
            await asyncio.sleep(8)
