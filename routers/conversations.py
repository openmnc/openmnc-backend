from permissions import require_permission, allowed
from datetime import datetime, timezone
from html import escape
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from auth import require_admin
from database import get_collection
from email_service import _send_email

router = APIRouter(prefix='/api/contact', tags=['lead-conversations'])
class Reply(BaseModel):
    subject: str = Field(min_length=3, max_length=160, pattern=r'^[^\r\n]+$')
    message: str = Field(min_length=1, max_length=10000)

def identifier(value):
    if not ObjectId.is_valid(value): raise HTTPException(400, 'Invalid lead ID')
    return ObjectId(value)

@router.get('/{lead_id}/messages')
async def messages(lead_id: str, user=Depends(require_permission("leads", "view"))):
    if not await get_collection('contact_submissions').find_one({'_id':identifier(lead_id)}):
        raise HTTPException(404, 'Lead not found')
    result=[]
    async for doc in get_collection('lead_messages').find({'lead_id':lead_id}).sort('created_at',1):
        doc['id']=str(doc.pop('_id')); result.append(doc)
    return result

@router.post('/{lead_id}/messages', status_code=201)
async def reply(lead_id: str, payload: Reply, user=Depends(require_permission("leads", "reply"))):
    lead=await get_collection('contact_submissions').find_one({'_id':identifier(lead_id)})
    if not lead: raise HTTPException(404, 'Lead not found')
    col=get_collection('lead_messages')
    data={'lead_id':lead_id,'subject':payload.subject,'message':payload.message,
          'recipient':lead['email'],'sender':user['email'],'direction':'outbound',
          'status':'sending','created_at':datetime.now(timezone.utc)}
    result=await col.insert_one(data)
    try:
        outcome=await _send_email(lead['email'],payload.subject,
            '<div style="font-family:Arial,sans-serif;max-width:640px;margin:auto;padding:32px;color:#182238"><h2>OpenMNC</h2><p>Hello '+escape(lead['name'])+',</p><div style="white-space:pre-wrap;line-height:1.7">'+escape(payload.message)+'</div><hr><p>Reply to this email to continue the conversation.</p></div>',payload.message)
        delivery='accepted' if outcome.get('status')=='sent' else 'failed'
        provider=outcome.get('provider','unknown')
        provider_message_id=outcome.get('message_id')
        correlation_id=outcome.get('correlation_id')
    except Exception:
        delivery='unknown'; provider='unknown'; provider_message_id=None; correlation_id=None
    await col.update_one({'_id':result.inserted_id},{'$set':{'status':delivery,'provider':provider,'provider_message_id':provider_message_id,'correlation_id':correlation_id,'updated_at':datetime.now(timezone.utc)}})
    return {'id':str(result.inserted_id),'status':delivery,'provider':provider,
            'detail':'Accepted by mail provider; inbox delivery is not confirmed.' if delivery=='accepted' else 'Sending failed or could not be confirmed. Check before resending.'}
