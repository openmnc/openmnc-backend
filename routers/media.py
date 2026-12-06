from permissions import allowed
from auth import get_current_user
"""
Media Router — /api/media
Handles Cloudinary image uploads for CMS (Blog covers, service icons, author photos).
Zero binary files stored in MongoDB.
"""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from auth import get_current_admin, require_author
from cloudinary_service import is_cloudinary_configured, upload_image_to_cloudinary

router = APIRouter(prefix="/api/media", tags=["media"])


@router.post("/upload")
async def upload_media(
    file: UploadFile = File(...),
    folder: str = Form("openmnc_cms"),
    user: dict = Depends(get_current_user),
):
    """
    Uploads an image file to Cloudinary CDN (admin/HR only).
    Returns the secure HTTPS URL to be saved in blog/service documents.
    """
    if not any(allowed(user,m,a) for m,a in [("blogs","create"),("blogs","edit"),("employees","edit"),("services","edit")]):
        raise HTTPException(403,"Media upload access required")
    if file.content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only image files (JPEG, PNG, WebP, GIF) are accepted.",
        )

    # Read binary bytes into memory for upload
    content = await file.read(10 * 1024 * 1024 + 1)
    if not content:
        raise HTTPException(400, "The uploaded image is empty.")
    if len(content) > 10 * 1024 * 1024:  # 10MB limit
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Image size exceeds 10MB limit.",
        )

    if not is_cloudinary_configured():
        # Helpful message for developer/admin
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cloudinary is not configured. Please add CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, and CLOUDINARY_API_SECRET to your environment variables.",
        )

    try:
        result = await upload_image_to_cloudinary(content, file.filename, folder=folder)
        return {
            "success": True,
            "url": result["url"],
            "public_id": result["public_id"],
            "format": result.get("format"),
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Image storage failed. Please retry or check storage configuration.",
        )


@router.get("/status")
async def connection_status(user: dict = Depends(get_current_user)):
    from database import get_database
    import asyncio
    database_ok = False
    try:
        await asyncio.wait_for(get_database().command("ping"), timeout=5)
        database_ok = True
    except Exception:
        pass
    return {"database": "connected" if database_ok else "unavailable",
            "photo_storage": "configured" if is_cloudinary_configured() else "not configured"}
