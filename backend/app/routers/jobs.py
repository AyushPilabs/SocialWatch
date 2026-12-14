from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query

from ..deps import get_config, get_db
from ..schemas import JobStartRequest
from ..services import scraper_bridge as sb

router = APIRouter()


@router.post("/start")
def start_job(req: JobStartRequest, background_tasks: BackgroundTasks,
             db=Depends(get_db), cfg=Depends(get_config)):
    result = sb.start_job(db, cfg, req)
    if req.trigger_immediate and result["immediate_targets"]:
        background_tasks.add_task(sb.trigger_immediate, cfg, result["immediate_targets"])
    return {"job_id": result["job_id"], "topic_id": result["topic_id"],
            "jobs_created": result["jobs_created"], "status": "collecting"}


@router.get("")
def list_jobs(limit: int = Query(50, ge=1, le=200), db=Depends(get_db)):
    return sb.list_jobs(db, limit)


@router.get("/{job_id}")
def job_status(job_id: str, db=Depends(get_db)):
    job = sb.get_job(db, job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job
