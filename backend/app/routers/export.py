import datetime as dt
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response

from socialwatch.exports import EXTENSIONS, FORMATS, query_posts

from ..deps import get_db
from ..services import scraper_bridge as sb

router = APIRouter()

MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "jsonl": "application/x-ndjson",
    "json": "application/json",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "platform_json": "application/zip",
}


@router.get("")
def export_records(
    format: str = "csv",
    platform: Optional[str] = None,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    keyword: Optional[str] = None,
    hashtag: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    db=Depends(get_db),
):
    if format not in FORMATS:
        raise HTTPException(400, f"unsupported format {format!r}; choose one of {sorted(FORMATS)}")
    filters = sb.clean_filters(platform=platform, category=category, subcategory=subcategory,
                               keyword=keyword, hashtag=hashtag, start=start, end=end)
    rows = query_posts(db, **filters)
    data = FORMATS[format](rows)
    name = f"socialwatch-{dt.datetime.now():%Y%m%d-%H%M%S}.{EXTENSIONS.get(format, format)}"
    return Response(content=data, media_type=MEDIA_TYPES[format],
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
