"""
Lesson Generations Polling API
==============================
Tracks background lesson generation progress.
Conforms strictly to the ALMA Express route convention:
    GET /api/v1/lesson-generations/job/{job_id}
    GET /api/v1/lesson-generations
"""

from typing import List, Dict, Any
from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks
from ...config import config
from ...storage import job_manager
from ..schemas import JobStatusResponse, FlatLessonGenerationRequest
from ..security import verify_api_key, rate_limiter, check_max_active_generations

router = APIRouter(
    prefix="/lesson-generations",
    tags=["Lesson Generations"],
    dependencies=[Depends(verify_api_key)]
)


def _with_envelope(job) -> Dict[str, Any]:
    """Return both Express-style {success, data} envelope and flat JobStatusResponse fields."""
    job_dict = job.model_dump(mode="json") if hasattr(job, "model_dump") else dict(job)
    return {"success": True, "data": job_dict, **job_dict}


@router.post("", status_code=202, dependencies=[Depends(rate_limiter)])
def start_flat_lesson_generation(request: FlatLessonGenerationRequest, background_tasks: BackgroundTasks):
    """
    Frontend-compatible async generation endpoint matching ALMA POST /api/v1/lesson-generations.
    Returns both `{ success: true, data: job }` and top-level `job_id`.
    """
    check_max_active_generations()
    create_req = request.to_lesson_create_request()
    spec = create_req.spec

    job = job_manager.create_job(
        topic=spec.topic,
        programming_language=spec.programming_language,
        grade_level=spec.grade_level,
        model=create_req.model or config.default_generator_model,
        course_id=spec.course_id,
        module_id=spec.module_id,
        requested_by=spec.created_by,
        metadata={"provider": create_req.provider, "whiteboard_generation": request.whiteboard_generation},
    )
    from ...worker import enqueue_generation_job
    enqueue_generation_job(job.job_id, create_req.model_dump(), background_tasks=background_tasks)
    return _with_envelope(job)


@router.get("/job/{job_id}")
@router.get("/{job_id}", include_in_schema=False)
def get_job_status(job_id: str):
    """Check the progress of a lesson generation job by its job ticket."""
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Lesson generation job '{job_id}' not found")
    return _with_envelope(job)


@router.get("", response_model=List[JobStatusResponse])
def list_generation_jobs():
    """List all tracked lesson generation jobs."""
    return job_manager.list_jobs()


# Direct /jobs alias router for RESTful /jobs/{job_id} client calls
jobs_alias_router = APIRouter(
    prefix="/jobs",
    tags=["Jobs"],
    dependencies=[Depends(verify_api_key)]
)


@jobs_alias_router.get("/{job_id}", response_model=JobStatusResponse)
def get_job_status_alias(job_id: str):
    """Check the progress of a lesson generation job by job ticket (/jobs/{job_id})."""
    return get_job_status(job_id)


@jobs_alias_router.get("", response_model=List[JobStatusResponse])
def list_jobs_alias():
    """List all tracked lesson generation jobs (/jobs)."""
    return list_generation_jobs()
