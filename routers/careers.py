"""
Careers & HR Application Portal Router — /api/careers
Features:
1. Public job listings with Google Jobs Schema support
2. Zero-Storage resume handling (Google Drive URLs)
3. Direct sync with Google Sheets for HR operations
4. Candidate status tracker API (tracking by email / OAuth sub)
5. Full admin HR applicant management
"""

import asyncio
from datetime import datetime, timezone
from typing import Optional, List

import os
import re
import uuid
import secrets
import hashlib
import logging
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile, File, Header, status
from pydantic import EmailStr

from auth import get_current_admin, require_editor
from database import get_collection
from google_service import append_candidate_to_google_sheet
from webhook_service import trigger_deploy_hook
from cloudinary_service import is_cloudinary_configured, upload_document_to_cloudinary
from cache import get_cached, set_cached, invalidate_cache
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
    response.headers["Cache-Control"] = "no-store"
    cache_key = f"careers:{department}:{job_type}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    col = get_collection("careers")
    query: dict = {"is_active": True, "$or": [{"application_deadline": None}, {"application_deadline": {"$gt": datetime.now(timezone.utc)}}]}
    if department:
        query["department"] = {"$regex": f"^{re.escape(department)}$", "$options": "i"}
    if job_type:
        query["type"] = {"$regex": f"^{re.escape(job_type)}$", "$options": "i"}

    cursor = col.find(query).sort("posted_at", -1)
    data = [_serialize(doc) async for doc in cursor]
    set_cached(cache_key, data)
    return data


@router.get("/all", response_model=List[CareerOut])
async def list_all_jobs_admin(user: dict = Depends(require_editor)):
    """Return all jobs including inactive for HR management (admin only)."""
    col = get_collection("careers")
    cursor = col.find({}).sort("posted_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get("/{job_id}", response_model=CareerOut)
async def get_job(job_id: str):
    """Return a single job posting by ID (public)."""
    col = get_collection("careers")
    if not ObjectId.is_valid(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid job ID")

    doc = await col.find_one({"_id": ObjectId(job_id), "is_active": True})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    return _serialize(doc)


# ---------------------------------------------------------------------------
# Admin HR Job Management Endpoints
# ---------------------------------------------------------------------------

@router.post("", response_model=CareerOut, status_code=status.HTTP_201_CREATED)
async def create_job(
    payload: CareerCreate,
    user: dict = Depends(require_editor),
):
    """Post a new job opening (admin/HR only)."""
    col = get_collection("careers")
    now = datetime.now(timezone.utc)
    data = payload.model_dump()
    data["posted_at"] = now
    data["updated_at"] = now

    result = await col.insert_one(data)
    created = await col.find_one({"_id": result.inserted_id})
    invalidate_cache("careers")
    asyncio.create_task(trigger_deploy_hook(f"Job Opening Created: {payload.title}"))
    return _serialize(created)


@router.put("/{job_id}", response_model=CareerOut)
async def update_job(
    job_id: str,
    payload: CareerUpdate,
    user: dict = Depends(require_editor),
):
    """Update an existing job opening (admin/HR only)."""
    col = get_collection("careers")
    if not ObjectId.is_valid(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid job ID")

    update_data = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None or k == "application_deadline"}
    if not update_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields provided to update")

    update_data["updated_at"] = datetime.now(timezone.utc)
    doc = await col.find_one_and_update(
        {"_id": ObjectId(job_id)},
        {"$set": update_data},
        return_document=True,
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    invalidate_cache("careers")
    asyncio.create_task(trigger_deploy_hook(f"Job Opening Updated: {job_id}"))
    return _serialize(doc)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: str,
    user: dict = Depends(require_editor),
):
    """Delete a job opening (admin/HR only)."""
    col = get_collection("careers")
    if not ObjectId.is_valid(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid job ID")

    result = await col.delete_one({"_id": ObjectId(job_id)})
    if result.deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job opening not found")
    invalidate_cache("careers")
    asyncio.create_task(trigger_deploy_hook(f"Job Opening Deleted: {job_id}"))
    return None


# ---------------------------------------------------------------------------
# Candidate Applications (Zero-Storage, Google Sheets Sync, Status Tracking)
# ---------------------------------------------------------------------------

ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx"}
MAX_RESUME_SIZE = 10 * 1024 * 1024  # 10 MB limit


@router.post("/upload-resume")
async def upload_candidate_resume(file: UploadFile = File(...)):
    """
    Direct candidate resume upload endpoint.
    Accepts PDF, DOC, DOCX up to 10MB.
    Uploads directly to Cloudinary CDN or saves safely to local storage,
    returning a clean secure URL.
    """
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext}'. Please upload a PDF or Word document (.pdf, .doc, .docx)."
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
            "url": result["url"], "public_id": result["public_id"],
            "resource_type": result.get("resource_type", "raw"),
            "purpose": "resume", "created_at": datetime.now(timezone.utc),
        })
        return {"url": result["url"], "filename": safe_filename, "storage": "cloudinary"}
    except Exception:
        logging.getLogger(__name__).exception("Resume storage failed")
        raise HTTPException(503, "Resume upload failed. Please retry or use a Google Drive link.")


@router.post("/apply", response_model=ApplicationReceipt, status_code=status.HTTP_201_CREATED)
async def submit_job_application(payload: JobApplicationCreate):
    """
    Candidate submits an application.
    - Zero-Storage: Resume URL points to Cloudinary CDN or Google Drive.
    - Automatically synced to HR Google Sheet.
    - Status set to 'Applied'.
    """
    data = payload.model_dump()
    if not ObjectId.is_valid(payload.job_id):
        raise HTTPException(400, "Please select a published opening.")
    job = await get_collection("careers").find_one({"_id": ObjectId(payload.job_id), "is_active": True})
    if not job:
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

    # Trigger non-blocking sync to Google Sheets
    try:
        await append_candidate_to_google_sheet(data)
    except Exception:
        pass

    return {"id": str(result.inserted_id), "tracking_code": tracking_code, "status": "Applied"}


@router.get("/track/my-applications", response_model=List[CandidateStatus])
async def track_candidate_applications(
    response: Response,
    email: EmailStr = Query(...),
    tracking_code: str = Header(..., alias="X-Tracking-Code", min_length=32, max_length=128),
):
    """
    Public candidate status tracker.
    Candidates can track real-time status of their applications (Applied, Under Review, Shortlisted, etc.).
    """
    app_col = get_collection("job_applications")
    response.headers["Cache-Control"] = "no-store"
    query = {"candidate_email": str(email).strip().lower(),
             "tracking_hash": hashlib.sha256(tracking_code.encode()).hexdigest()}

    cursor = app_col.find(query).sort("applied_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get("/admin/applications", response_model=List[JobApplicationOut])
async def list_all_applications_admin(
    job_id: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    user: dict = Depends(require_editor),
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


@router.put("/admin/applications/{application_id}/status", response_model=JobApplicationOut)
async def update_application_status_admin(
    application_id: str,
    payload: JobApplicationStatusUpdate,
    user: dict = Depends(require_editor),
):
    """HR updates candidate application status, notes, or interview dates (admin only)."""
    app_col = get_collection("job_applications")
    if not ObjectId.is_valid(application_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid application ID")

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
    return _serialize(doc)


@router.delete("/admin/applications/{application_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_application_admin(
    application_id: str,
    user: dict = Depends(require_editor),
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
