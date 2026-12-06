"""
Cloudinary Media Service for OpenMNC LLP
Handles zero-storage image and asset uploads.
Images are uploaded directly to Cloudinary CDN; only clean HTTPS URLs are saved to the database.
Zero binary blobs, zero base64 strings in MongoDB.
"""

import os
import asyncio
from dotenv import load_dotenv
load_dotenv()
import logging
from typing import Dict, Any, Optional

logger = logging.getLogger("openmnc.cloudinary_service")

CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME", "")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY", "")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET", "")


def is_cloudinary_configured() -> bool:
    return bool(CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET)


async def upload_image_to_cloudinary(
    file_bytes: bytes,
    filename: str,
    folder: str = "openmnc_cms",
) -> Dict[str, Any]:
    """
    Uploads raw image bytes to Cloudinary.
    Returns dict with secure_url, public_id, width, height, format.
    """
    if not is_cloudinary_configured():
        logger.warning("[Cloudinary] Credentials not configured. Please set CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET.")
        raise ValueError("Cloudinary credentials are not configured in environment variables.")

    try:
        import cloudinary
        import cloudinary.uploader

        cloudinary.config(
            cloud_name=CLOUDINARY_CLOUD_NAME,
            api_key=CLOUDINARY_API_KEY,
            api_secret=CLOUDINARY_API_SECRET,
            secure=True,
        )

        # Upload binary stream
        response = await asyncio.to_thread(cloudinary.uploader.upload,
            file_bytes,
            folder=folder,
            resource_type="image",
            overwrite=True,
        )

        return {
            "url": response.get("secure_url"),
            "asset_id": response.get("asset_id"),
            "public_id": response.get("public_id"),
            "format": response.get("format"),
            "width": response.get("width"),
            "height": response.get("height"),
        }
    except Exception as e:
        logger.error(f"[Cloudinary] Upload failed: {e}")
        raise RuntimeError(f"Cloudinary upload failed: {str(e)}")


async def upload_document_to_cloudinary(
    file_bytes: bytes,
    filename: str,
    folder: str = "openmnc_resumes",
) -> Dict[str, Any]:
    """
    Uploads resumes and documents (PDF, DOCX) to Cloudinary.
    Uses resource_type='auto' to properly store non-image raw documents.
    """
    if not is_cloudinary_configured():
        logger.warning("[Cloudinary] Credentials not configured. Please set Cloudinary keys in .env.")
        raise ValueError("Cloudinary credentials are not configured in environment variables.")

    try:
        import cloudinary
        import cloudinary.uploader

        cloudinary.config(
            cloud_name=CLOUDINARY_CLOUD_NAME,
            api_key=CLOUDINARY_API_KEY,
            api_secret=CLOUDINARY_API_SECRET,
            secure=True,
        )

        response = await asyncio.to_thread(cloudinary.uploader.upload,
            file_bytes,
            folder=folder,
            resource_type="raw",
            public_id=f"resume_{filename}",
            overwrite=True,
        )

        return {
            "url": response.get("secure_url"),
            "asset_id": response.get("asset_id"),
            "public_id": response.get("public_id"),
            "format": response.get("format"),
            "bytes": response.get("bytes"),
            "resource_type": response.get("resource_type", "raw"),
        }
    except Exception as e:
        logger.error(f"[Cloudinary] Document upload failed: {e}")
        raise RuntimeError(f"Cloudinary document upload failed: {str(e)}")


async def delete_cloudinary_asset(public_id: str, resource_type: str):
    import cloudinary
    import cloudinary.uploader
    cloudinary.config(cloud_name=CLOUDINARY_CLOUD_NAME, api_key=CLOUDINARY_API_KEY,
                      api_secret=CLOUDINARY_API_SECRET, secure=True)
    result = await asyncio.to_thread(cloudinary.uploader.destroy, public_id,
                                    resource_type=resource_type, invalidate=True)
    if result.get("result") not in {"ok", "not found"}:
        raise RuntimeError("Storage deletion did not complete")
