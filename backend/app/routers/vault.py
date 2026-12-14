from typing import Optional

from fastapi import APIRouter, Depends, Query

from ..deps import get_config, get_db
from ..services import scraper_bridge as sb

router = APIRouter()


@router.get("/categories")
def categories(
    platform: Optional[str] = None,
    media_type: Optional[str] = None,
    search: Optional[str] = None,
    db=Depends(get_db),
):
    return sb.get_categories(db, platform=platform, media_type=media_type, search=search)


@router.get("/posts")
def posts(
    category: Optional[str] = None,
    platform: Optional[str] = None,
    media_type: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(24, ge=1, le=100),
    db=Depends(get_db),
):
    rows, total = sb.get_posts(db, category=category, platform=platform, media_type=media_type,
                               search=search, page=page, limit=limit)
    return {"total": total, "page": page, "limit": limit, "posts": rows}


@router.get("/storage-info")
def storage_info(cfg=Depends(get_config)):
    return sb.storage_info(cfg)
