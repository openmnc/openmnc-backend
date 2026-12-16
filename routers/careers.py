from permissions import require_permission, allowed
"""
Careers & HR Application Portal Router — /api/careers
Features:
1. Public job listings with Google Jobs Schema support
2. Zero-Storage resume handling (Google Drive URLs)
3. Direct sync with Google Sheets for HR operations
4. Candidate status tracker API (tracking by email / OAuth sub)
5. Full admin HR applicant management
"""

from datetime import datetime, timezone, timedelta
from typing import Optional, List

import os
import re
import uuid
import secrets
import hashlib
import logging
from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, UploadFile, File, Header, status
from pydantic import EmailStr, BaseModel, Field
from jose import jwt, JWTError
import hmac

from auth import get_current_admin, require_editor, create_access_token, JWT_SECRET, JWT_ALGORITHM
from database import get_collection
from google_service import append_candidate_to_google_sheet
from webhook_service import trigger_deploy_hook
from cloudinary_service import is_cloudinary_configured, upload_document_to_cloudinary
from cache import get_cached, set_cached, invalidate_cache
import spam_guard
from models.career import (
    ApplicationReceipt, CandidateStatus,
    CareerCreate,
    CareerOut,
    CareerUpdate,
    JobApplicationCreate,
    JobApplicationOut,
    JobApplicationStatusUpdate,
)

router = APIRouter(prefix="/api/careers", tags=["careers"])


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


# ---------------------------------------------------------------------------
# Public Job Endpoints
# ---------------------------------------------------------------------------

@router.get("", response_model=List[CareerOut])
async def list_jobs(
    response: Response,
    department: Optional[str] = Query(None),
    job_type: Optional[str] = Query(None),
):
    """Return all active job openings (public), cached in RAM."""
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    cache_key = f"careers:{department}:{job_type}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    col = get_collection("careers")
    query: dict = {"is_active": True, "listing_status":{"$nin":["Paused","Closed"]}, "$or": [{"application_deadline": None}, {"application_deadline": {"$gt": datetime.now(timezone.utc)}}]}
    if department:
        query["department"] = {"$regex": f"^{re.escape(department)}$", "$options": "i"}
    if job_type:
        query["type"] = {"$regex": f"^{re.escape(job_type)}$", "$options": "i"}

    cursor = col.find(query).sort("posted_at", -1)
    data = [_serialize(doc) async for doc in cursor]
    set_cached(cache_key, data)
    return data


@router.get("/all", response_model=List[CareerOut])
async def list_all_jobs_admin(user: dict = Depends(require_permission("jobs", "view"))):
    """Return all jobs including inactive for HR management (admin only)."""
    col = get_collection("careers")
    cursor = col.find({}).sort("posted_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get("/{job_id}", response_model=CareerOut)
async def get_job(job_id: str, response: Response):
    """Return a single job posting by ID (public)."""
    col = get_collection("careers")
    canonical_id = job_id.rsplit('--', 1)[-1]
    query={'_id':ObjectId(canonical_id)} if ObjectId.is_valid(canonical_id) else {'slug':job_id}
    query['is_active']=True
    query['listing_status']={'$nin':['Paused','Closed']}
    doc = await col.find_one(query)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    return _serialize(doc)


# ---------------------------------------------------------------------------
# Admin HR Job Management Endpoints
# ---------------------------------------------------------------------------

@router.post("", response_model=CareerOut, status_code=status.HTTP_201_CREATED)
async def create_job(
    payload: CareerCreate,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("jobs", "create")),
):
    """Post a new job opening (admin/HR only)."""
    col = get_collection("careers")
    now = datetime.now(timezone.utc)
    data = payload.model_dump()
    if payload.salary_min is not None and payload.salary_max is not None and payload.salary_max < payload.salary_min: raise HTTPException(422,'Maximum pay must be at least minimum pay')
    data['slug']=payload.slug or re.sub(r'[^a-z0-9]+','-',payload.title.lower()).strip('-')
    data['is_active']=payload.is_active and payload.listing_status=='Open'
    data["posted_at"] = now
    data["updated_at"] = now

    result = await col.insert_one(data)
    created = await col.find_one({"_id": result.inserted_id})
    invalidate_cache("careers")
    background_tasks.add_task(trigger_deploy_hook, f"Job Opening Created: {payload.title}")
    return _serialize(created)


@router.put("/{job_id}", response_model=CareerOut)
async def update_job(
    job_id: str,
    payload: CareerUpdate,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("jobs", "edit")),
):
    """Update an existing job opening (admin/HR only)."""
    col = get_collection("careers")
    if not ObjectId.is_valid(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid job ID")

    update_data = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None or k in {"application_deadline","salary_min","salary_max"}}
    if not update_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields provided to update")

    if 'listing_status' in update_data: update_data['is_active']=update_data['listing_status']=='Open' and update_data.get('is_active',True)
    current=await col.find_one({'_id':ObjectId(job_id)})
    if not current: raise HTTPException(404,'Opening not found')
    merged={**current,**update_data}
    if merged.get('salary_min') is not None and merged.get('salary_max') is not None and merged['salary_max']<merged['salary_min']: raise HTTPException(422,'Maximum pay must be at least minimum pay')
    update_data["updated_at"] = datetime.now(timezone.utc)
    doc = await col.find_one_and_update(
        {"_id": ObjectId(job_id)},
        {"$set": update_data},
        return_document=True,
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    invalidate_cache("careers")
    background_tasks.add_task(trigger_deploy_hook, f"Job Opening Updated: {job_id}")
    return _serialize(doc)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("jobs", "delete")),
):
    """Delete a job opening (admin/HR only)."""
    col = get_collection("careers")
    if not ObjectId.is_valid(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid job ID")

    result = await col.delete_one({"_id": ObjectId(job_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    invalidate_cache("careers")
    background_tasks.add_task(trigger_deploy_hook, f"Job Opening Deleted: {job_id}")
    return None


# ---------------------------------------------------------------------------
# Candidate Applications (Zero-Storage, Google Sheets Sync, Status Tracking)
# ---------------------------------------------------------------------------

ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx", ".png", ".jpg", ".jpeg", ".webp"}
MAX_RESUME_SIZE = 10 * 1024 * 1024  # 10 MB limit


@router.post("/upload-resume")
async def upload_candidate_resume(file: UploadFile = File(...), request: Request = None):
    """
    Direct candidate resume upload endpoint.
    Accepts PDF, DOC, DOCX up to 10MB.
    Uploads directly to Cloudinary CDN or saves safely to local storage,
    returning a clean secure URL.
    """
    spam_guard.enforce_rate_limit("upload", request)
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext}'. Please upload a PDF, image, or Word document."
        )

    content = await file.read(MAX_RESUME_SIZE + 1)
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(content) > MAX_RESUME_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File size exceeds 10MB limit. Please compress or link via Google Drive."
        )

    clean_base = re.sub(r"[^a-zA-Z0-9_\-]", "_", os.path.splitext(file.filename or "resume")[0])
    safe_filename = f"{clean_base}_{uuid.uuid4().hex[:8]}{ext}"

    if not is_cloudinary_configured():
        raise HTTPException(503, "Resume storage is unavailable. Please use a Google Drive resume link.")
    try:
        result = await upload_document_to_cloudinary(content, safe_filename)
        await get_collection("media_assets").insert_one({
            "url": result["url"], "public_id": result["public_id"], "asset_id": result.get("asset_id"),
            "filename": safe_filename,
            "resource_type": result.get("resource_type", "raw"),
            "purpose": "resume", "created_at": datetime.now(timezone.utc),
        })
        return {"url": result["url"], "filename": safe_filename, "storage": "cloudinary"}
    except Exception:
        logging.getLogger(__name__).exception("Resume storage failed")
        raise HTTPException(503, "Resume upload failed. Please retry or use a Google Drive link.")


@router.post("/apply", response_model=ApplicationReceipt, status_code=status.HTTP_201_CREATED)
async def submit_job_application(payload: JobApplicationCreate, request: Request = None):
    """
    Candidate submits an application.
    - Zero-Storage: Resume URL points to Cloudinary CDN or Google Drive.
    - Automatically synced to HR Google Sheet.
    - Status set to 'Applied'.
    """
    data = payload.model_dump()
    # Bot and spam protection (see spam_guard.py). Older pages without guard fields still work.
    spam_guard.enforce_rate_limit("apply", request, str(payload.candidate_email))
    if spam_guard.is_honeypot_tripped(data):
        # Look like a normal success so bots learn nothing; nothing is saved or emailed.
        return {"id": "0" * 24, "tracking_code": secrets.token_urlsafe(32), "status": "Applied"}
    spam_guard.enforce_fill_time(data)
    spam_guard.strip_guard_fields(data)
    if not ObjectId.is_valid(payload.job_id):
        raise HTTPException(400, "Please select a published opening.")
    job = await get_collection("careers").find_one({"_id": ObjectId(payload.job_id), "is_active": True})
    if not job or job.get("listing_status","Open")!="Open":
        raise HTTPException(409, "This opening is no longer accepting applications.")
    deadline = job.get("application_deadline")
    if deadline and deadline.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
        raise HTTPException(409, "The application deadline has passed.")
    data["job_title"] = job["title"]
    data["candidate_email"] = str(payload.candidate_email).strip().lower()
    from urllib.parse import urlparse
    for field in ["resume_google_drive_url", "resume_file_url", "portfolio_or_github_url", "linkedin_url"]:
        value = data.get(field)
        if value and (urlparse(value).scheme != "https" or not urlparse(value).netloc):
            raise HTTPException(400, "Resume and portfolio links must use a valid HTTPS URL.")
    if data.get("resume_file_url"):
        asset = await get_collection("media_assets").find_one({"url": data["resume_file_url"], "purpose": "resume"})
        if not asset:
            raise HTTPException(400, "Please upload your resume again.")

    # Validation: Must have either uploaded resume or Google Drive link
    if not data.get("resume_google_drive_url") and not data.get("resume_file_url"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide your resume by uploading a file or pasting a Google Drive link."
        )

    app_col = get_collection("job_applications")
    now = datetime.now(timezone.utc)
    tracking_code = secrets.token_urlsafe(32)
    data["tracking_hash"] = hashlib.sha256(tracking_code.encode()).hexdigest()
    data["status"] = "Applied"
    data["applied_at"] = now
    data["updated_at"] = now

    result = await app_col.insert_one(data)
    created = await app_col.find_one({"_id": result.inserted_id})

    from notifications import enqueue_event
    await enqueue_event('new_candidate', {'summary': f"{data['candidate_name']} applied for {data['job_title']} ({data['candidate_email']}).", 'url':f'/admin/applications?candidate={result.inserted_id}'})
    await enqueue_event('new_candidate_basic', {'summary': f"A new application was received for {data['job_title']}. The HR team has the applicant details and will review it.", 'url':'/admin/careers'})
    await enqueue_event('candidate_acknowledgement', {
        'email': data['candidate_email'],
        'summary': f"Thank you, {data['candidate_name']}. We received your application.\n\nRole: {data['job_title']}\nStatus: Applied\n\nYour private tracking code: {tracking_code}\n\nKeep this code safe. You can also verify your email with a one-time code in the candidate tracker.",
        'url': '/careers/track',
    })
    # Trigger non-blocking sync to Google Sheets
    try:
        await append_candidate_to_google_sheet(data)
    except Exception:
        pass

    return {"id": str(result.inserted_id), "tracking_code": tracking_code, "status": "Applied"}


class CandidateOtpRequest(BaseModel):
    email: EmailStr


class CandidateOtpVerify(BaseModel):
    email: EmailStr
    otp: str = Field(pattern=r"^\d{6}$")


def _candidate_otp_hash(email: str, code: str) -> str:
    return hmac.new(JWT_SECRET.encode(), f"candidate:{email}:{code}".encode(), hashlib.sha256).hexdigest()


@router.post("/track/request-otp")
async def request_candidate_otp(payload: CandidateOtpRequest, background_tasks: BackgroundTasks):
    """Send an email verification code only to an address with an application."""
    email = str(payload.email).strip().lower()
    message = "If an application matches this email, a verification code is on its way. Delivery may take a few minutes."
    application = await get_collection("job_applications").find_one({"candidate_email": email})
    if not application:
        return {"message": message, "expires_in_minutes": 15}
    now = datetime.now(timezone.utc)
    collection = get_collection("candidate_tracker_otps")
    existing = await collection.find_one({"_id": email})
    if existing:
        created = existing.get("created_at")
        if created and (now - (created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created)).total_seconds() < 60:
            raise HTTPException(429, "Please wait one minute before requesting another code")
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    await collection.update_one({"_id": email}, {"$set": {
        "code_hash": _candidate_otp_hash(email, code), "created_at": now,
        "expires_at": now + timedelta(minutes=15), "attempts": 0,
    }}, upsert=True)
    from email_service import send_otp_email
    background_tasks.add_task(send_otp_email, email, code, application.get("candidate_name"), "candidate")
    return {"message": message, "expires_in_minutes": 15}


@router.post("/track/verify-otp")
async def verify_candidate_otp(payload: CandidateOtpVerify):
    email = str(payload.email).strip().lower()
    collection = get_collection("candidate_tracker_otps")
    record = await collection.find_one({"_id": email})
    now = datetime.now(timezone.utc)
    if not record or record.get("attempts", 0) >= 5 or not record.get("expires_at"):
        raise HTTPException(400, "Invalid or expired verification code")
    expiry = record["expires_at"]
    if (expiry.replace(tzinfo=timezone.utc) if expiry.tzinfo is None else expiry) <= now:
        raise HTTPException(400, "Invalid or expired verification code")
    if not hmac.compare_digest(record.get("code_hash", ""), _candidate_otp_hash(email, payload.otp)):
        await collection.update_one({"_id": email}, {"$inc": {"attempts": 1}})
        raise HTTPException(400, "Invalid or expired verification code")
    await collection.delete_one({"_id": email})
    token = create_access_token({"sub": email, "purpose": "candidate_tracker"}, expires_delta=timedelta(minutes=30))
    return {"session_token": token, "expires_in_minutes": 30}


@router.get("/track/my-applications", response_model=List[CandidateStatus])
async def track_candidate_applications(
    response: Response,
    email: EmailStr = Query(...),
    tracking_code: Optional[str] = Header(None, alias="X-Tracking-Code", min_length=32, max_length=128),
    candidate_session: Optional[str] = Header(None, alias="X-Candidate-Session"),
):
    """
    Public candidate status tracker.
    Candidates can track real-time status of their applications (Applied, Under Review, Shortlisted, etc.).
    """
    app_col = get_collection("job_applications")
    response.headers["Cache-Control"] = "no-store"
    query = {"candidate_email": str(email).strip().lower()}
    verified = False
    if candidate_session:
        try:
            token = jwt.decode(candidate_session, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            verified = token.get("purpose") == "candidate_tracker" and token.get("sub") == query["candidate_email"]
        except JWTError:
            verified = False
    if not verified:
        if not tracking_code:
            raise HTTPException(401, "Tracking code or verified candidate session required")
        query["tracking_hash"] = hashlib.sha256(tracking_code.encode()).hexdigest()

    cursor = app_col.find(query).sort("applied_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get("/admin/applications", response_model=List[JobApplicationOut])
async def list_all_applications_admin(
    job_id: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    user: dict = Depends(require_permission("candidates", "view")),
):
    """HR view of all job applications with status filters (admin only)."""
    app_col = get_collection("job_applications")
    query: dict = {}
    if job_id:
        query["job_id"] = job_id
    if status_filter:
        query["status"] = status_filter

    cursor = app_col.find(query).sort("applied_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get("/admin/applications/{application_id}/resume")
async def view_application_resume(
    application_id: str,
    download: bool = Query(False),
    user: dict = Depends(require_permission("candidates", "view")),
):
    """Serve a stored resume to authorized HR without exposing a raw delivery URL."""
    if not ObjectId.is_valid(application_id):
        raise HTTPException(400, "Invalid application ID")
    application = await get_collection("job_applications").find_one({"_id": ObjectId(application_id)})
    if not application:
        raise HTTPException(404, "Application not found")
    resume_url = application.get("resume_file_url")
    if not resume_url:
        raise HTTPException(404, "No uploaded resume is attached to this application")
    asset = await get_collection("media_assets").find_one({"url": resume_url, "purpose": "resume"})
    if not asset:
        raise HTTPException(404, "Resume storage record not found")
    if not is_cloudinary_configured():
        raise HTTPException(503, "Resume storage is unavailable")

    import cloudinary
    import cloudinary.api
    import cloudinary.utils
    import httpx
    from cloudinary_service import CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET

    asset_id = asset.get("asset_id")
    if not asset_id:
        # Older uploads stored a public ID but not the immutable asset ID.
        cloudinary.config(cloud_name=CLOUDINARY_CLOUD_NAME, api_key=CLOUDINARY_API_KEY,
                          api_secret=CLOUDINARY_API_SECRET, secure=True)
        try:
            details = await __import__("asyncio").to_thread(
                cloudinary.api.resource, asset["public_id"], resource_type=asset.get("resource_type", "raw"))
            asset_id = details["asset_id"]
            await get_collection("media_assets").update_one({"_id": asset["_id"]}, {"$set": {"asset_id": asset_id}})
        except Exception:
            logging.getLogger(__name__).exception("Could not resolve legacy resume asset ID")
            raise HTTPException(503, "Resume lookup failed. Please check Cloudinary access settings")

    params = {"asset_id": asset_id, "timestamp": int(datetime.now(timezone.utc).timestamp())}
    params["signature"] = cloudinary.utils.api_sign_request(params, CLOUDINARY_API_SECRET)
    params["api_key"] = CLOUDINARY_API_KEY
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(f"https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/asset/download", params=params)
    except httpx.RequestError:
        logging.getLogger(__name__).exception("Resume retrieval failed")
        raise HTTPException(503, "Resume storage is temporarily unavailable")
    if response.status_code != 200:
        logging.getLogger(__name__).error("Cloudinary resume download failed: HTTP %s %s", response.status_code, response.text[:300])
        raise HTTPException(503, "Cloudinary blocked this resume. Enable PDF and ZIP delivery in Cloudinary Security settings, then retry")
    if len(response.content) > MAX_RESUME_SIZE:
        raise HTTPException(502, "Stored resume exceeds the allowed size")
    filename = asset.get("filename") or os.path.basename(asset.get("public_id", "resume"))
    ext = os.path.splitext(filename)[1].lower()
    media_type = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".doc": "application/msword", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}.get(ext)
    if not media_type:
        raise HTTPException(415, "Unsupported resume format")
    if ext == ".pdf" and not response.content.startswith(b"%PDF-"):
        raise HTTPException(502, "Stored resume is not a valid PDF")
    disposition = "attachment" if download or ext not in {".pdf", ".png", ".jpg", ".jpeg", ".webp"} else "inline"
    filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", filename)
    return Response(response.content, media_type=media_type, headers={
        "Content-Disposition": f'{disposition}; filename="{filename}"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    })


@router.put("/admin/applications/{application_id}/status", response_model=JobApplicationOut)
async def update_application_status_admin(
    application_id: str,
    payload: JobApplicationStatusUpdate,
    user: dict = Depends(require_permission("candidates", "update_stage")),
):
    """HR updates candidate application status, notes, or interview dates (admin only)."""
    app_col = get_collection("job_applications")
    if not ObjectId.is_valid(application_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid application ID")

    if payload.status=="Joined":
        raise HTTPException(409,"Use employee onboarding to mark a candidate as joined")
    now = datetime.now(timezone.utc)
    update_data = {
        "status": payload.status,
        "updated_at": now,
    }
    if payload.hr_internal_notes is not None:
        update_data["hr_internal_notes"] = payload.hr_internal_notes
    if payload.interview_date is not None:
        update_data["interview_date"] = payload.interview_date

    doc = await app_col.find_one_and_update(
        {"_id": ObjectId(application_id)},
        {"$set": update_data, "$push": {"activity_log": {
            "status": payload.status, "note": payload.hr_internal_notes or "",
            "interview_date": payload.interview_date, "by": user["email"], "at": now,
        }}},
        return_document=True,
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    from notifications import enqueue_event
    await enqueue_event('candidate_updated', {'summary':f"{doc['candidate_name']}: {payload.status}",'url':'/admin/applications'})
    return _serialize(doc)


@router.delete("/admin/applications/{application_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_application_admin(
    application_id: str,
    user: dict = Depends(require_permission("candidates", "delete")),
):
    """Permanently delete a candidate job application (admin/HR only)."""
    app_col = get_collection("job_applications")
    if not ObjectId.is_valid(application_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid application ID")

    application = await app_col.find_one({"_id": ObjectId(application_id)})
    if not application:
        raise HTTPException(404, "Application not found")
    resume_url = application.get("resume_file_url")
    if resume_url:
        asset = await get_collection("media_assets").find_one({"url": resume_url, "purpose": "resume"})
        shared = await app_col.count_documents({"resume_file_url": resume_url, "_id": {"$ne": ObjectId(application_id)}})
        if asset and not shared:
            from cloudinary_service import delete_cloudinary_asset
            try:
                await delete_cloudinary_asset(asset["public_id"], asset.get("resource_type", "raw"))
                await get_collection("media_assets").delete_one({"_id": asset["_id"]})
            except Exception:
                raise HTTPException(503, "Resume deletion failed. Application retained; please retry.")
    result = await app_col.delete_one({"_id": ObjectId(application_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    return None


from pydantic import BaseModel, Field
class ActivityInput(BaseModel):
    action: str = Field(min_length=2,max_length=100)
    note: str = Field(min_length=1,max_length=3000)

@router.post('/admin/applications/{application_id}/activity',response_model=JobApplicationOut)
async def log_activity(application_id:str,payload:ActivityInput,user=Depends(require_permission('candidates','log_activity'))):
    if not ObjectId.is_valid(application_id): raise HTTPException(400,'Invalid application ID')
    doc=await get_collection('job_applications').find_one_and_update({'_id':ObjectId(application_id)},{'$push':{'activity_log':{'action':payload.action,'note':payload.note,'by':user['email'],'at':datetime.now(timezone.utc)}},'$set':{'updated_at':datetime.now(timezone.utc)}},return_document=True)
    if not doc: raise HTTPException(404,'Application not found')
    return _serialize(doc)
