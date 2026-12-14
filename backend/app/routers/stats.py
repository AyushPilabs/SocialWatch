from typing import Optional

from fastapi import APIRouter, Depends

from ..deps import get_config, get_db
from ..services import scraper_bridge as sb

router = APIRouter()


@router.get("")
def get_stats(
    platform: Optional[str] = None,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    keyword: Optional[str] = None,
    hashtag: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    search: Optional[str] = None,
    db=Depends(get_db),
    cfg=Depends(get_config),
):
    filters = sb.clean_filters(platform=platform, category=category, subcategory=subcategory,
                               keyword=keyword, hashtag=hashtag, start=start, end=end)
    data = sb.get_stats(db, cfg, filters)
    # additive fields for the media-vault hero stat cards (TOTAL POSTS already in data["totals"])
    vault_counts = sb.vault_media_counts(db, category=category, platform=platform, search=search)
    data["videos"] = vault_counts["videos"]
    data["images"] = vault_counts["images"]
    data["active_source"] = "postgresql"
    return data
