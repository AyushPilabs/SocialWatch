from fastapi import APIRouter, Depends, HTTPException, Request

from ..deps import get_config, get_db
from ..services import scraper_bridge as sb
from ..utils import ranged_response

router = APIRouter()


@router.get("/{media_id}")
def get_media(media_id: int, request: Request, db=Depends(get_db), cfg=Depends(get_config)):
    path, mime = sb.get_media_file(db, cfg, media_id)
    if not path:
        raise HTTPException(404, "media not downloaded or not found")
    return ranged_response(path, mime, request.headers.get("range"))
