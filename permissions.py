"""Permissions shared by API checks and admin navigation."""
from copy import deepcopy
from fastapi import Depends, HTTPException
from auth import get_current_user

MODULES = {
 'jobs':['view','create','edit','delete'], 'candidates':['view','update_stage','log_activity','delete','onboard'],
 'blogs':['view','create','edit','publish','delete'], 'leads':['view','edit','reply','delete'],
 'employees':['view_basic','edit','manage_bonuses','view_vault'], 'services':['view','edit'],
 'site_sections':['view','edit'], 'team':['manage'],
}
def default_permissions(role):
    p={m:{a:False for a in actions} for m,actions in MODULES.items()}
    if role=='admin':
        for m in MODULES:
            for action in MODULES[m]: p[m][action]=True
    elif role in ('editor','hr_operations'):
        for m in ['jobs','candidates','blogs']:
            for a in p[m]: p[m][a]=a!='delete'
        p['employees']['view_basic']=True; p['employees']['edit']=True
    elif role=='author':
        p['blogs'].update(view=True,create=True,edit=True)
    elif role in ('sales','counselor'):
        p['leads'].update(view=True,edit=True,reply=True)
    p['blogs']['allowed_categories']=['all']
    p['site_sections']['allowed_section_ids']=[]
    return p

def effective_permissions(member):
    p=default_permissions(member.get('role','employee'))
    for m,values in (member.get('permissions') or {}).items():
        if m in p: p[m].update(values)
    # Confidential vault is always owner-only, regardless of a saved toggle.
    p['employees']['view_vault']=False
    return p

def allowed(user,module,action):
    return user.get('is_owner',False) or bool(user.get('permissions',default_permissions(user.get('role'))).get(module,{}).get(action,False))

def require_permission(module,action):
    async def check(user=Depends(get_current_user)):
        if not allowed(user,module,action): raise HTTPException(403,'You do not have access to this action.')
        return user
    return check

async def require_owner(user=Depends(get_current_user)):
    if not user.get('is_owner'): raise HTTPException(403,'Owner access required.')
    return user
