from permissions import require_permission, allowed
"""
Blogs router — /api/blogs
Dynamic, AI-optimized blogging engine for OpenMNC LLP.
"""

import re
from datetime import datetime, timezone
from typing import Optional, List

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status

from auth import get_current_admin, require_author
from database import get_collection
from models.blog import BlogCreate, BlogOut, BlogUpdate
from webhook_service import trigger_deploy_hook
from cache import get_cached, set_cached, invalidate_cache

router = APIRouter(prefix="/api/blogs", tags=["blogs"])


def _serialize(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    if "faqs" not in doc or doc["faqs"] is None:
        doc["faqs"] = []
    return doc


@router.get("", response_model=List[BlogOut])
async def list_blogs(
    response: Response,
    category: Optional[str] = Query(None, description="Filter by category"),
    search: Optional[str] = Query(None, description="Search in title or content"),
    limit: int = Query(20, ge=1, le=100),
    skip: int = Query(0, ge=0),
):
    """
    Return all published blog posts (public), cached in RAM.
    """
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    cache_key = f"blogs:list:{category}:{search}:{limit}:{skip}"
    
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    col = get_collection("blogs")
    query: dict = {"is_published": True}

    if category and category.lower() != "all":
        query["category"] = {"$regex": f"^{re.escape(category)}$", "$options": "i"}

    if search:
        query["$or"] = [
            {"title": {"$regex": re.escape(search), "$options": "i"}},
            {"excerpt": {"$regex": re.escape(search), "$options": "i"}},
            {"tags": {"$in": [search]}},
        ]

    cursor = col.find(query).sort("created_at", -1).skip(skip).limit(limit)
    data = [_serialize(doc) async for doc in cursor]
    set_cached(cache_key, data)
    return data


@router.get("/admin/all", response_model=List[BlogOut])
async def list_all_blogs_admin(
    user: dict = Depends(require_permission("blogs", "view")),
):
    """Return all blog posts including drafts for HR/Admin CMS."""
    col = get_collection("blogs")
    scope=user.get("permissions",{}).get("blogs",{}).get("allowed_categories",[])
    query={} if user.get("is_owner") or "all" in scope else {"category":{"$in":scope}}
    cursor = col.find(query).sort("created_at", -1)
    return [_serialize(doc) async for doc in cursor]


@router.get('/discovery.txt', response_class=__import__('fastapi.responses',fromlist=['PlainTextResponse']).PlainTextResponse)
async def discovery_feed():
    lines=['# OpenMNC published stories']
    async for doc in get_collection('blogs').find({'is_published':True}).sort('created_at',-1).limit(200):
        lines.append(f"- [{doc['title']}](https://openmnc.com/blog/{doc['slug']}): {doc.get('excerpt','')}")
    return '\n'.join(lines)


@router.get("/{slug}", response_model=BlogOut)
async def get_blog_by_slug(slug: str, response: Response):
    """
    Retrieve single blog post by slug (cached in RAM).
    """
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    cache_key = f"blog:{slug}"
    
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    col = get_collection("blogs")
    doc = await col.find_one_and_update(
        {"slug": slug, "is_published": True},
        {"$inc": {"views_count": 1}},
        return_document=True,
    )
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Blog post with slug '{slug}' not found",
        )
    res = _serialize(doc)
    set_cached(cache_key, res)
    return res


@router.post("", response_model=BlogOut, status_code=status.HTTP_201_CREATED)
async def create_blog(
    payload: BlogCreate,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("blogs", "create")),
):
    """Create a new blog post (admin/HR only)."""
    col = get_collection("blogs")

    scope=user.get("permissions",{}).get("blogs",{}).get("allowed_categories",[])
    if not user.get("is_owner") and "all" not in scope and payload.category not in scope: raise HTTPException(403,"Category access denied")
    if payload.is_published and not allowed(user,"blogs","publish"): raise HTTPException(403,"Publishing permission required")

    # Check for slug collision
    existing = await col.find_one({"slug": payload.slug})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Blog post with slug '{payload.slug}' already exists",
        )

    now = datetime.now(timezone.utc)
    data = payload.model_dump()
    data["views_count"] = 0
    data["created_at"] = now
    data["updated_at"] = now

    result = await col.insert_one(data)
    created = await col.find_one({"_id": result.inserted_id})
    invalidate_cache("blog")
    background_tasks.add_task(trigger_deploy_hook, f"Blog {'Published' if payload.is_published else 'Created'}: {payload.slug}")
    return _serialize(created)


@router.put("/{slug}", response_model=BlogOut)
async def update_blog(
    slug: str,
    payload: BlogUpdate,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("blogs", "edit")),
):
    """Update an existing blog post (admin/HR only)."""
    col = get_collection("blogs")
    existing=await col.find_one({"slug":slug})
    if not existing: raise HTTPException(404,"Article not found")
    scope=user.get("permissions",{}).get("blogs",{}).get("allowed_categories",[])
    if not user.get("is_owner") and "all" not in scope and (existing["category"] not in scope or (payload.category is not None and payload.category not in scope)): raise HTTPException(403,"Category access denied")
    if (payload.is_published is True or existing.get("is_published")) and not allowed(user,"blogs","publish"): raise HTTPException(403,"Publishing permission required")
    update_data = payload.model_dump(exclude_unset=True)

    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided to update",
        )

    update_data["updated_at"] = datetime.now(timezone.utc)

    # Check slug conflict if slug is being updated
    if "slug" in update_data and update_data["slug"] != slug:
        conflict = await col.find_one({"slug": update_data["slug"]})
        if conflict:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Blog with slug '{update_data['slug']}' already exists",
            )

    doc = await col.find_one_and_update(
        {"slug": slug},
        {"$set": update_data},
        return_document=True,
    )
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Blog post with slug '{slug}' not found",
        )
    invalidate_cache("blog")
    background_tasks.add_task(trigger_deploy_hook, f"Blog Updated: {slug}")
    return _serialize(doc)


@router.delete("/{slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_blog(
    slug: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("blogs", "delete")),
):
    """Delete a blog post (admin/HR only)."""
    col = get_collection("blogs")
    scope=user.get("permissions",{}).get("blogs",{}).get("allowed_categories",[])
    query={"slug":slug}
    if not user.get("is_owner") and "all" not in scope: query["category"]={"$in":scope}
    result = await col.delete_one(query)
    if result.deleted_count == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Blog post with slug '{slug}' not found",
        )
    invalidate_cache("blog")
    background_tasks.add_task(trigger_deploy_hook, f"Blog Deleted: {slug}")
    return None
