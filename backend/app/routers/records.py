from typing import Optional

from fastapi import APIRouter, Depends, Query

from ..deps import get_db
from ..services import scraper_bridge as sb

router = APIRouter()


@router.get("")
def list_records(
    page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=200),
    sort: str = "collected",
    platform: Optional[str] = None,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    keyword: Optional[str] = None,
    hashtag: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    db=Depends(get_db),
):
    filters = sb.clean_filters(platform=platform, category=category, subcategory=subcategory,
                               keyword=keyword, hashtag=hashtag, start=start, end=end)
    rows, total = sb.records_query(db, page=page, limit=limit, sort=sort, **filters)
    return {"total": total, "page": page, "limit": limit, "records": rows}
