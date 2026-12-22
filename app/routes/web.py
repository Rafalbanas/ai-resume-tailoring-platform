import json
import logging
import re
import secrets
import time
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.core.security import new_csrf_token, require_session, validate_csrf
from app.models.candidate import Interest
from app.models.job import JobExtraction, JobRequest, JobTextRequest, JobUrlRequest
from app.models.resume import TailoredResume
from app.models.skills import SkillEvidence, VerifiedSkill
from app.services.ai_provider import AIProviderError
from app.services.analysis_refresh import refresh_analysis_context
from app.services.artifact_transaction import commit_artifacts, staged_artifacts
from app.services.evidence_gaps import profile_questions
from app.services.fact_catalog import FactCatalog
from app.services.fact_validator import FactValidator
from app.services.manual_resume import check_edit, truth_lock_level
from app.services.offer_dates import offer_deadline_view
from app.services.processing import cpu_work
from app.services.profile_loader import save_master_profile
from app.services.profile_photo import ProfilePhotoError
from app.services.resume_editor import apply_resume_edits
from app.services.storage import DraftDataError, compute_pre_fit_diff
from app.services.summary_confirmation import account_context, require_confirmation, summary_review
from app.services.task_manager import TaskKind, TaskStatus, compute_idempotency_key
from app.services.ui_language import ui_text

router = APIRouter()
logger = logging.getLogger(__name__)


def context(request: Request, **values):
    activity = queue_activity(request, values.get('task')) if getattr(request.state, 'authenticated', False) else {}
    return {
        "request": request,
        "account_username": request.app.state.auth_store.username if getattr(request.state, "authenticated", False) else "",
        "app_root_path": request.scope.get("root_path", ""),
        "engine_primary": getattr(getattr(request.app.state, "settings", None), "active_llm_provider", "unknown"),
        "engine_fallback": "gemini" if request.app.state.provider.fallback_enabled else "none",
        "fallback_enabled": request.app.state.provider.fallback_enabled,
        "demo_mode": request.app.state.settings.demo_mode,
        "ollama_model": getattr(getattr(request.app.state, "settings", None), "ollama_model", "unknown"),
        "gemini_model": getattr(getattr(request.app.state, "settings", None), "gemini_model", "unknown"),
        "csrf_token": getattr(request.state, "csrf_token", ""),
        "asset_version": getattr(getattr(request.app.state, "settings", None), "app_build_sha", ""),
        "queue_activity": activity,
        "offer_deadline_view": offer_deadline_view,
        "task_activity": activity,
        **values,
    }


def limit_request(request):
    if not getattr(request.state, 'rate_checked', False):
        request.app.state.limiter.check(request.client.host if request.client else 'unknown')
        request.state.rate_checked = True


def guard(request: Request) -> None:
    require_session(request)


def queue_activity(request: Request, task=None):
    activity = request.app.state.task_manager.activity_for(task)
    for field in ('running_tasks', 'queued_tasks'):
        for row in activity[field]:
            row['stage'] = ui_text(row['stage'])
    return activity


def queue_control_guard(request, csrf_token):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ''), request.app.state.settings.csrf_secret)


@router.get('/queue/status')
async def queue_status(request: Request):
    guard(request)
    activity = await run_in_threadpool(queue_activity, request)
    payload = {'activity': activity}
    if request.query_params.get('panel') == '1':
        payload['panel_html'] = request.app.state.templates.env.get_template('queue_panel.html').render(
            request=request, queue_activity=activity,
            app_root_path=request.scope.get('root_path', ''), csrf_token=getattr(request.state, 'csrf_token', ''))
    return JSONResponse(payload, headers={'Cache-Control': 'no-store'})


@router.post('/queue/{action}')
async def control_queue(request: Request, action: Literal['pause', 'resume'], csrf_token: Annotated[str, Form()]):
    queue_control_guard(request, csrf_token)
    request.app.state.task_manager.set_paused(action == 'pause')
    return RedirectResponse(f"{request.scope.get('root_path', '')}/diagnostics#live-queue-panel", status_code=303)


@router.post('/queue/tasks/{task_id}/reject')
async def reject_queued_task(request: Request, task_id: str, csrf_token: Annotated[str, Form()]):
    queue_control_guard(request, csrf_token)
    request.app.state.task_manager.reject_queued(task_id)
    return RedirectResponse(f"{request.scope.get('root_path', '')}/diagnostics#live-queue-panel", status_code=303)


@router.post('/queue/tasks/{task_id}/cancel-batch')
async def cancel_batch_task(request: Request, task_id: str, csrf_token: Annotated[str, Form()]):
    queue_control_guard(request, csrf_token)
    if request.app.state.settings.demo_mode:
        raise HTTPException(403, 'Batch cancellation is disabled for the demo account')
    request.app.state.task_manager.request_batch_cancel(task_id)
    return RedirectResponse(f"{request.scope.get('root_path', '')}/tasks/{task_id}/view", status_code=303)


@router.post('/queue/tasks/{task_id}/delete')
async def delete_task_entry(request: Request, task_id: str, csrf_token: Annotated[str, Form()]):
    queue_control_guard(request, csrf_token)
    request.app.state.task_manager.delete_inactive_entry(task_id)
    return RedirectResponse(f"{request.scope.get('root_path', '')}/history", status_code=303)


@router.post('/queue/tasks/{task_id}/retry')
async def retry_queue_entry(request: Request, task_id: str, csrf_token: Annotated[str, Form()]):
    queue_control_guard(request, csrf_token)
    return await retry_task(request, task_id, csrf_token)


def draft_error_response(request: Request, *, missing: bool):
    return request.app.state.templates.TemplateResponse(
        request=request, name="draft_error.html", status_code=404 if missing else 422,
        context=context(request, draft_missing=missing),
    )


async def ollama_model_options(request: Request) -> dict:
    provider = getattr(request.app.state.provider, "providers", {}).get("ollama")
    if provider is None:
        return {"ollama_models": [], "ollama_models_unavailable": True}
    try:
        return {"ollama_models": await provider.available_models(), "ollama_models_unavailable": False}
    except Exception:
        logger.warning("Ollama model listing unavailable")
        return {"ollama_models": [], "ollama_models_unavailable": True}


def _skill_id(name: str) -> str:
    return "skill_" + "_".join(re.findall(r"[a-z0-9]+", name.casefold()))


def _evidence_options(request: Request) -> list[dict[str, str]]:
    return request.app.state.skills_bank.catalog.for_prompt()


def _skill_from_form(form, existing: VerifiedSkill | None = None) -> VerifiedSkill:
    evidence = list(existing.evidence) if existing else []
    source_type = str(form.get("evidence_source_type", "")).strip()
    source_id = str(form.get("evidence_source_id", "")).strip()
    description = str(form.get("evidence_description", "")).strip()
    if source_type and source_id and description:
        if source_type == "manual_verified" and form.get("manual_confirm") != "on":
            raise ValueError("Manual verification must be explicitly confirmed.")
        evidence.append(SkillEvidence(source_type=source_type, source_id=source_id, description=description))
    name = str(form.get("name", "")).strip()
    aliases = [item.strip() for item in str(form.get("aliases", "")).replace(",", "\n").splitlines() if item.strip()]
    return VerifiedSkill(
        id=existing.id if existing else _skill_id(name), name=name,
        category=str(form.get("category", "")).strip(), subcategory=str(form.get("subcategory", "")).strip(),
        level=str(form.get("level", "basic")), verified=form.get("verified") == "on",
        allowed_in_cv=form.get("allowed_in_cv") == "on", enabled=existing.enabled if existing else True,
        priority=int(form.get("priority", 5)), aliases=aliases, evidence=evidence,
        notes=str(form.get("notes", "")).strip(), cv_wording=str(form.get("cv_wording", "")).strip(),
    )


@router.post("/api/extract-job-url", response_model=JobExtraction)
async def extract_job_url(request: Request, payload: JobUrlRequest):
    guard(request)
    limit_request(request)
    validate_csrf(
        request.headers.get("X-CSRF-Token", ""),
        request.cookies.get(request.app.state.settings.csrf_cookie_name, ""),
        request.app.state.settings.csrf_secret,
    )
    result = await request.app.state.job_extractor.extract(payload.url)
    if result.extraction_method == "manual_required":
        logger.info("Job URL requires manual input", extra={"stage": "job_extract"})
    else:
        logger.info("Job URL extracted", extra={"stage": "job_extract", "method": result.extraction_method})
    return result


@router.post("/api/clean-job-text", response_model=JobExtraction)
async def clean_job_text(request: Request, payload: JobTextRequest):
    guard(request)
    limit_request(request)
    validate_csrf(request.headers.get("X-CSRF-Token", ""),
                  request.cookies.get(request.app.state.settings.csrf_cookie_name, ""),
                  request.app.state.settings.csrf_secret)
    from app.services.job_extractors.pasted import clean_pasted_offer

    candidate = clean_pasted_offer(payload.text, payload.url)
    from app.services.job_extractors.deadline import labelled_deadline
    candidate.offer_valid_until = labelled_deadline(payload.text)
    return request.app.state.job_extractor._result(candidate, payload.url, "html" if candidate.usable else "manual_required",
                                                   pasted=payload.text)


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, from_task: str | None = None, from_draft: str | None = None,
                from_cv: str | None = None, from_offer: str | None = None):
    guard(request)
    if not request.app.state.profile_status.valid and not any((from_task, from_draft, from_cv, from_offer)):
        return RedirectResponse("/profile/import", status_code=303)
    default_provider = getattr(request.app.state.settings, "active_llm_provider", "ollama")
    form_data = {
        "company": "",
        "role": "",
        "job_description": "",
        "job_url": "",
        "offer_valid_until": "",
        "salary_range": "",
        "llm_provider": default_provider,
        "tailoring_level": 0.0,
        "selected_ollama_model": "",
        "ollama_context": 65536,
        "workflow": "job",
        "source_cv": "",
        "cv_name": "",
    }
    if from_offer:
        search = request.app.state.job_search
        offer = search.lookup(search.imports, from_offer)
        if not offer:
            raise HTTPException(404, "Search import expired. Select the offer again.")
        form_data.update(offer)
    elif from_task:
        task = request.app.state.task_manager.get_task(from_task)
        if task and task.payload:
            job_payload = task.payload.get("job", {})
            form_data["company"] = job_payload.get("company", "")
            form_data["role"] = job_payload.get("role", "")
            form_data["job_description"] = job_payload.get("job_description", "")
            form_data["recruitment_notice"] = job_payload.get("recruitment_notice", "")
            form_data["job_url"] = job_payload.get("job_url", "")
            form_data['offer_valid_until'] = job_payload.get('offer_valid_until') or ''
            from app.services.offer_salary import extract_offer_salary
            form_data['salary_range'] = job_payload.get('salary_range', extract_offer_salary(form_data['job_description']))
            draft_id = (task.result or {}).get('draft_id')
            if draft_id:
                try:
                    saved_job, _ = request.app.state.storage.load_draft(draft_id)
                    form_data['offer_valid_until'] = saved_job.offer_valid_until or ''
                    form_data['salary_range'] = saved_job.salary_range
                except (OSError, ValueError):
                    pass
            form_data["tailoring_level"] = job_payload.get("tailoring_level", 0.0)
            form_data["llm_provider"] = task.payload.get("llm_provider", default_provider)
            form_data["selected_ollama_model"] = task.payload.get("ollama_model", "")
            form_data["ollama_context"] = task.payload.get("ollama_context", 32768)
            form_data.update({k: job_payload.get(k, "") for k in
                              ("workflow", "custom_instructions", "cv_name", "source_cv")})

    elif from_draft:
        try:
            job, _ = request.app.state.storage.load_draft(from_draft)
        except (OSError, ValueError, KeyError):
            raise HTTPException(status_code=404, detail="Analysis draft not found") from None
        form_data.update(job.model_dump(mode='json'))

    elif from_cv:
        try:
            job, _, _, metadata = request.app.state.storage.load_application(from_cv)
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "Saved CV not found") from exc
        form_data.update(job.model_dump(mode="json"))
        form_data["source_cv"] = from_cv
        form_data["cv_name"] = metadata.get("cv_name", job.cv_name or job.role)

    form_data.update(await ollama_model_options(request))
    form_data["saved_cvs"] = request.app.state.storage.history()
    return request.app.state.templates.TemplateResponse(
        request=request, name="index.html", context=context(request, **form_data)
    )


@router.post("/analyze")
async def analyze(
    request: Request,
    csrf_token: Annotated[str, Form()],
    company: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "",
    job_description: Annotated[str, Form()] = "",
    recruitment_notice: Annotated[str, Form(max_length=3000)] = "",
    job_url: Annotated[str, Form()] = "",
    offer_valid_until: Annotated[str, Form(max_length=10)] = "",
    salary_range: Annotated[str, Form(max_length=500)] = "",
    llm_provider: Annotated[str, Form()] = "auto",
    ollama_model: Annotated[str, Form(max_length=200)] = "",
    ollama_context: Annotated[int, Form(ge=32768, le=131072)] = 65536,
    tailoring_level: Annotated[float, Form(ge=0, le=1)] = 0.0,
    workflow: Annotated[Literal["job", "custom"], Form()] = "job",
    cv_name: Annotated[str, Form(max_length=150)] = "",
    source_cv: Annotated[str, Form(max_length=241)] = "",
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    if len(job_description) > request.app.state.settings.max_job_description_chars:
        raise HTTPException(status_code=413, detail="CV instructions are too long" if workflow == "custom" else "Job description is too long")
    if ollama_context not in {32768, 65536, 98304, 131072}:
        raise HTTPException(status_code=422, detail="Choose a context of 32768, 65536, 98304 or 131072 tokens")
    try:
        from app.services.offer_salary import extract_offer_salary
        job = JobRequest(company=company if workflow == "job" else "Custom CV",
                         role=role.strip() if workflow == "job" else cv_name.strip() or "Custom CV",
                         job_url=(job_url or None) if workflow == "job" else None,
                         offer_valid_until=offer_valid_until if workflow == 'job' else None,
                         salary_range=(salary_range.strip() or extract_offer_salary(job_description)) if workflow == 'job' else '',
                         job_description=job_description if workflow == "job" else "",
                         recruitment_notice=recruitment_notice if workflow == "job" else "",
                         custom_instructions=job_description if workflow == "custom" else "",
                         workflow=workflow, cv_name=cv_name, source_cv=source_cv,
                         tailoring_level=tailoring_level)
        if job.recruitment_notice and (await request.form()).get('policy_reviewed') != 'on':
            raise HTTPException(409, 'Review employer restrictions before using AI. Use Paste Existing CV for manual editing.')
        if source_cv:
            request.app.state.storage.load_application(source_cv)
    except (OSError, KeyError) as exc:
        raise HTTPException(404, "Selected saved CV is unavailable. Choose another source.") from exc
    except ValidationError:
        return request.app.state.templates.TemplateResponse(
            request=request, name="index.html",
            context=context(
                request,
                 error=("Enter at least 10 characters of CV instructions and a name up to 150 characters."
                        if workflow == "custom" else "Check the form fields and paste a complete job description."),
                 workflow=workflow, cv_name=cv_name, source_cv=source_cv,
                 custom_instructions=job_description if workflow == "custom" else "",
                 saved_cvs=request.app.state.storage.history(),
                company=company,
                role=role,
                job_description=job_description,
                job_url=job_url,
                offer_valid_until=offer_valid_until,
                salary_range=salary_range,
                llm_provider=llm_provider,
                tailoring_level=tailoring_level,
                selected_ollama_model=ollama_model,
                ollama_context=ollama_context,
                **await ollama_model_options(request),
            ),
            status_code=422,
        )

    # Compute idempotency key to prevent duplicate runs on rapid clicks or retries
    key = compute_idempotency_key(
        "tailor",
        company=company.strip(),
        role=role.strip(),
        job_description=job_description.strip(),
        job_url=job_url.strip(),
        offer_valid_until=job.offer_valid_until.isoformat() if job.offer_valid_until else '',
        salary_range=job.salary_range,
        llm_provider=llm_provider.strip(),
        ollama_model=ollama_model if llm_provider in {"auto", "ollama"} else "",
        ollama_context=ollama_context if llm_provider in {"auto", "ollama"} else 32768,
        tailoring_level=tailoring_level,
        workflow=workflow, cv_name=cv_name, source_cv=source_cv,
    )

    task = await run_in_threadpool(request.app.state.task_manager.find_active_by_idempotency_key, key)
    if not task:
        task = request.app.state.task_manager.create_task(
            kind=TaskKind.TAILOR,
            payload={
                "job": job.model_dump(mode="json"),
                "llm_provider": llm_provider,
                "ollama_model": ollama_model,
                "ollama_context": ollama_context,
            },
            idempotency_key=key,
        )

    accept = request.headers.get("accept", "")
    is_xhr = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if "application/json" in accept or is_xhr:
        return JSONResponse(
            status_code=202,
            content={
                "task_id": task.task_id,
                "status": task.status.value,
                "status_url": f"/tasks/{task.task_id}",
                "view_url": f"/tasks/{task.task_id}/view",
            },
        )

    response = request.app.state.templates.TemplateResponse(
        request=request, name="task_progress.html",
        context=context(request, task=task),
        status_code=202,
    )
    response.headers["Location"] = f"/tasks/{task.task_id}/view"
    response.headers["X-Task-ID"] = task.task_id
    return response


@router.get("/tasks/{task_id}")
async def get_task_status(request: Request, task_id: str):
    guard(request)
    task = request.app.state.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    payload = task.model_dump(mode="json", exclude={"payload": {"job_search"}})
    payload["stage"] = ui_text(task.stage)
    payload["error"] = ui_text(task.error) if task.error else None
    payload['activity'] = await run_in_threadpool(queue_activity, request, task)
    from app.services.deployment_status import deployment_status
    payload['deployment'] = await run_in_threadpool(deployment_status, request.app.state.deployment_data_dir)
    return JSONResponse(content=payload, headers={'Cache-Control': 'no-store'})


@router.get('/deployment/status')
async def get_deployment_status(request: Request):
    guard(request)
    from app.services.deployment_status import deployment_status
    status = await run_in_threadpool(deployment_status, request.app.state.deployment_data_dir)
    return JSONResponse(status, headers={'Cache-Control': 'no-store'})


@router.post('/retailor/{source_type}/{source_id}')
async def retailor_saved_analysis(request: Request, source_type: Literal['draft', 'application'], source_id: str,
                                 csrf_token: Annotated[str, Form()],
                                 tailoring_level: Annotated[float, Form(ge=0, le=1)],
                                 llm_provider: Annotated[str, Form()] = 'auto'):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ''),
                  request.app.state.settings.csrf_secret)
    try:
        if source_type == 'draft':
            job, response = request.app.state.storage.load_draft(source_id)
            analysis = response.analysis
        else:
            job, _, _, _ = request.app.state.storage.load_application(source_id)
            from app.models.job import JobAnalysis
            folder = request.app.state.storage.application_folder(source_id)
            analysis = JobAnalysis.model_validate_json((folder / 'analysis.json').read_text())
    except (OSError, ValidationError, ValueError) as exc:
        raise HTTPException(404, 'Saved analysis not found') from exc
    if not analysis.is_reliable:
        raise HTTPException(409, 'Saved analysis requires review. Analyze the offer again first.')
    job = JobRequest.model_validate({**job.model_dump(), 'tailoring_level': tailoring_level})
    import hashlib
    snapshot = json.dumps({
        'job': job.model_dump(mode='json'), 'analysis': analysis.model_dump(mode='json'),
        'profile': request.app.state.profile.model_dump(mode='json'),
        'skills': [skill.model_dump(mode='json') for skill in request.app.state.skills_bank.skills],
    }, sort_keys=True)
    key = compute_idempotency_key('retailor', source_type=source_type, source_id=source_id,
                                  revision=hashlib.sha256(snapshot.encode()).hexdigest(), provider=llm_provider)
    task = await run_in_threadpool(request.app.state.task_manager.find_active_by_idempotency_key, key)
    if not task:
        task = request.app.state.task_manager.create_task(TaskKind.TAILOR, payload={
            'job': job.model_dump(mode='json'), 'reuse_analysis': analysis.model_dump(mode='json'),
            'llm_provider': llm_provider,
        }, idempotency_key=key)
    return RedirectResponse(f"{request.scope.get('root_path', '')}/tasks/{task.task_id}/view", status_code=303)


@router.get("/tasks/{task_id}/view", response_class=HTMLResponse)
async def task_progress_view(request: Request, task_id: str):
    guard(request)
    task = request.app.state.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status == TaskStatus.COMPLETED and task.result and task.result.get("redirect_url") and 'job_search' not in task.payload:
        return RedirectResponse(url=task.result["redirect_url"], status_code=303)
    from app.services.deployment_status import deployment_status
    deploy = await run_in_threadpool(deployment_status, request.app.state.deployment_data_dir)
    return request.app.state.templates.TemplateResponse(
        request=request, name="task_progress.html",
        context=context(request, task=task, deployment_status=deploy),
    )


@router.post("/tasks/{task_id}/retry")
async def retry_task(
    request: Request,
    task_id: str,
    csrf_token: Annotated[str, Form()] = "",
):
    guard(request)
    limit_request(request)
    if csrf_token:
        validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)

    task = request.app.state.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    # If the task is still running or queued, redirect directly to avoid duplicate creation
    if task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING):
        return RedirectResponse(url=f"/tasks/{task.task_id}/view", status_code=303)

    # Check for another active task sharing the same idempotency key
    active_task = await run_in_threadpool(request.app.state.task_manager.find_active_by_idempotency_key, task.idempotency_key)
    if active_task:
        return RedirectResponse(url=f"/tasks/{active_task.task_id}/view", status_code=303)

    retry_key = compute_idempotency_key(
        task.kind.value,
        retry_from=task.task_id,
        attempt=str(time.time()),
    )
    request.app.state.task_manager.retain_history(task)
    retry_payload = dict(task.payload)
    if task.idempotency_key.startswith('batch:'):
        # Older batch children predate explicit consent. Do not lose their local
        # default when a UI retry receives a new, non-batch idempotency key.
        retry_payload.setdefault('allow_fallback', False)
    new_task = request.app.state.task_manager.create_task(
        kind=task.kind,
        payload=retry_payload,
        idempotency_key=retry_key,
    )

    accept = request.headers.get("accept", "")
    is_xhr = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if "application/json" in accept or is_xhr:
        return JSONResponse(
            status_code=202,
            content={
                "task_id": new_task.task_id,
                "status": new_task.status.value,
                "status_url": f"/tasks/{new_task.task_id}",
                "view_url": f"/tasks/{new_task.task_id}/view",
            },
        )

    return RedirectResponse(url=f"/tasks/{new_task.task_id}/view", status_code=303)



@router.get("/analysis/{draft_id}", response_class=HTMLResponse)
async def analysis_view(request: Request, draft_id: str):
    guard(request)
    try:
        job, response = request.app.state.storage.load_draft(draft_id)
    except FileNotFoundError:
        return draft_error_response(request, missing=True)
    except (DraftDataError, json.JSONDecodeError, ValidationError):
        logger.exception("Could not open draft %s", draft_id)
        return draft_error_response(request, missing=False)
    response.analysis = refresh_analysis_context(
        response.analysis, job, request.app.state.profile, request.app.state.skills_bank,
    )
    validation = FactValidator(request.app.state.profile, request.app.state.skills_bank, response.analysis,
        review_key=request.app.state.settings.csrf_secret).validate(response.resume, job)
    checked = validation.resume
    review = summary_review(checked, request.app.state.profile, request.app.state.settings.csrf_secret,
        account_context(request.app.state.auth_store.username, 'draft', draft_id))
    if job.workflow == "custom":
        resume_html = await cpu_work(request, request.app.state.pdf_generator.render_preview,
                                    checked, request.app.state.profile, template_name="modern_sidebar")
        return request.app.state.templates.TemplateResponse(
            request=request, name="custom_cv_draft.html", context=context(
                request, job=job, draft_id=draft_id, resume_html=resume_html,
                summary_review=review, validation_warnings=validation.warnings,
                provider_used=response.provider_used, model_used=response.model_used))
    from app.services.resume_editorial import editorial_issues
    return request.app.state.templates.TemplateResponse(
        request=request, name="analysis.html",
        context=context(
            request,
            job=job,
            analysis=response.analysis,
            token_usage=response.token_usage,
            evidence_questions=profile_questions(response.analysis, request.app.state.profile),
            draft_id=draft_id,
            summary_review=review,
            tailoring_resume=checked,
            editorial_warnings=list(dict.fromkeys([*validation.editorial_warnings,
                *editorial_issues(checked, request.app.state.profile)])),
            provider_used=getattr(response, "provider_used", "unknown"),
            model_used=getattr(response, "model_used", "unknown"),
            fallback_used=getattr(response, "fallback_used", False),
            fallback_reason=getattr(response, "fallback_reason", None),
        ),
    )


@router.post("/analysis/{draft_id}/evidence")
async def save_analysis_evidence(request: Request, draft_id: str):
    guard(request)
    form = await request.form()
    validate_csrf(str(form.get("csrf_token", "")), request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    from app.services.evidence_gaps import answer_fact
    from app.services.profile_enrichment import apply_enrichment
    try:
        _, response = request.app.state.storage.load_draft(draft_id)
        question = next((q for q in profile_questions(response.analysis, request.app.state.profile)
                         if q["id"] == form.get("question_id")), None)
        if question is None:
            raise ValueError("This question is not a current evidence gap.")
        fact = answer_fact(question, str(form.get("answer", "")), str(form.get("scope", "")),
                           str(form.get("experience_context", "")), str(form.get("details", "")),
                           consent=form.get("save_consent") == "on")
        plan = {"summary_facts": [fact]}
        if question.get("owner"):
            plan = {question["kind"] + "_facts": [{"owner": question["owner"], "facts": [fact]}]}
        apply_enrichment(request.app.state.settings.data_dir, plan)
        from app.services.profile_loader import load_master_profile
        profile, status = load_master_profile(request.app.state.settings)
        request.app.state.profile, request.app.state.profile_status = profile, status
        # Providers hold this bank object: update it in place so later analyses
        # use the saved facts without a restart or a separate scoring system.
        request.app.state.skills_bank.profile = profile
        request.app.state.skills_bank.catalog = FactCatalog(profile)
    except (ValueError, FileNotFoundError, ValidationError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f"{request.scope.get('root_path', '')}/analysis/{draft_id}?evidence_saved=1", status_code=303)


@router.post("/generate/{draft_id}")
async def generate(request: Request, draft_id: str, csrf_token: Annotated[str, Form()],
                    template_name: Annotated[Literal["modern_sidebar", "ats_classic"], Form()] = "modern_sidebar",
                     summary_confirmed: Annotated[str, Form()] = '', summary_token: Annotated[str, Form()] = '',
                     cv_name: Annotated[str, Form(max_length=150)] = '',
                     background_export: Annotated[bool, Form()] = False):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        from app.services.draft_export import export_draft, prepare_draft_export
        options = dict(template_name=template_name, summary_confirmed=summary_confirmed,
                       summary_token=summary_token, cv_name=cv_name)
        job, _, _, _ = prepare_draft_export(request.app.state, draft_id, summary_confirmed=summary_confirmed,
                                           summary_token=summary_token, cv_name=cv_name)
    except FileNotFoundError:
        return draft_error_response(request, missing=True)
    except (DraftDataError, json.JSONDecodeError, ValidationError):
        logger.exception("Could not generate from draft %s", draft_id)
        return draft_error_response(request, missing=False)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if background_export:
        manager = request.app.state.task_manager
        key = compute_idempotency_key('export', draft_id=draft_id, **options)
        task = manager.find_by_idempotency_key(key)
        if task is None:
            task = manager.create_task(TaskKind.EXPORT, {'draft_id': draft_id, 'export_options': options,
                'job': {'company': job.company, 'role': job.role}}, key)
            manager.retain_history(task)
        return RedirectResponse(f"{request.scope.get('root_path', '')}/tasks/{task.task_id}/view", status_code=303)
    try:
        slug = await export_draft(request.app.state, draft_id, **options)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RedirectResponse(f"{request.scope.get('root_path', '')}/preview/{slug}", status_code=303)


@router.get("/preview/{slug}", response_class=HTMLResponse)
async def preview(request: Request, slug: str):
    guard(request)
    try:
        job, resume, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValidationError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    resume_html = await cpu_work(request, request.app.state.pdf_generator.render_preview,
        resume,
        request.app.state.profile,
        metadata.get("layout_guide"),
        template_name=metadata.get("template_name", "modern_sidebar"),
        photo_enabled=metadata.get("photo_enabled", request.app.state.profile_photo.exists()),
        interactive_photo=metadata.get("template_name", "modern_sidebar") == "modern_sidebar",
    )
    pre_fit = request.app.state.storage.load_pre_fit_resume(slug)
    pre_fit_diff = compute_pre_fit_diff(pre_fit, resume)
    return request.app.state.templates.TemplateResponse(
        request=request, name="resume_preview.html",
        context=context(
            request,
            slug=slug,
            job=job,
            metadata=metadata,
            resume_html=resume_html,
            photo_available=request.app.state.profile_photo.exists(),
            pre_fit_diff=pre_fit_diff,
            summary_review=summary_review(resume, request.app.state.profile, request.app.state.settings.csrf_secret,
                account_context(request.app.state.auth_store.username, 'saved', slug), metadata.get('summary_confirmation', '')),
        ),
    )


def _refresh_photo_artifacts(request: Request, slug: str, *, photo_enabled: bool, template_name: str | None = None) -> bool:
    """Refresh only presentation artifacts; resume text and generated baseline stay untouched."""
    try:
        _, resume, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValidationError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    template_name = template_name or metadata.get("template_name", "modern_sidebar")
    enabled = bool(
        photo_enabled and template_name == "modern_sidebar" and request.app.state.profile_photo.exists()
    )
    folder = request.app.state.storage.application_folder(slug)
    with staged_artifacts(folder) as staged:
        request.app.state.pdf_generator.generate(
            resume, request.app.state.profile, staged / "resume.pdf", metadata.get("layout_guide"),
            template_name=template_name, photo_enabled=enabled,
        )
        request.app.state.docx_generator(
            resume, request.app.state.profile, staged / "resume.docx",
            photo_path=request.app.state.profile_photo.path, photo_enabled=enabled,
            template_name=template_name,
        )
        commit_artifacts(folder, staged, lambda: request.app.state.storage.update_presentation(slug, photo_enabled=enabled, template_name=template_name,
            modern_photo_enabled=photo_enabled if template_name == "modern_sidebar" else metadata.get("modern_photo_enabled", metadata.get("photo_enabled", False))))
    return enabled


def _validate_ajax_csrf(request: Request) -> None:
    validate_csrf(
        request.headers.get("X-CSRF-Token", ""),
        request.cookies.get(request.app.state.settings.csrf_cookie_name, ""),
        request.app.state.settings.csrf_secret,
    )


def _save_and_refresh_photo(request, slug, filename, mime, content, *, crop_x, crop_y, crop_zoom):
    request.app.state.profile_photo.save(filename, mime, content, crop_x=crop_x, crop_y=crop_y, crop_zoom=crop_zoom)
    return _refresh_photo_artifacts(request, slug, photo_enabled=True)


def _remove_and_refresh_photo(request, slug):
    request.app.state.profile_photo.remove()
    return _refresh_photo_artifacts(request, slug, photo_enabled=False)


@router.post("/preview/{slug}/photo")
async def upload_preview_photo(
    request: Request,
    slug: str,
    photo: Annotated[UploadFile, File()],
    crop_x: Annotated[float, Form()] = 50.0,
    crop_y: Annotated[float, Form()] = 50.0,
    crop_zoom: Annotated[float, Form()] = 1.0,
):
    guard(request)
    limit_request(request)
    _validate_ajax_csrf(request)
    try:
        request.app.state.storage.application_folder(slug)
        content = await photo.read(request.app.state.settings.profile_photo_max_bytes + 1)
        enabled = await cpu_work(request, _save_and_refresh_photo, request, slug,
            photo.filename or "photo", photo.content_type or "", content,
            crop_x=crop_x, crop_y=crop_y, crop_zoom=crop_zoom)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    except ProfilePhotoError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unexpected error uploading profile photo")
        return JSONResponse({"ok": False, "error": "Could not read this image."}, status_code=422)
    finally:
        await photo.close()
    return {"ok": True, "photo_enabled": enabled}


@router.post("/preview/{slug}/photo/use")
async def use_preview_photo(request: Request, slug: str):
    guard(request)
    limit_request(request)
    _validate_ajax_csrf(request)
    if not request.app.state.profile_photo.exists():
        return JSONResponse({"ok": False, "error": "No saved profile photo is available."}, status_code=404)
    return {"ok": True, "photo_enabled": await cpu_work(request, _refresh_photo_artifacts, request, slug, photo_enabled=True)}


@router.post("/preview/{slug}/photo/hide")
async def hide_preview_photo(request: Request, slug: str):
    guard(request)
    limit_request(request)
    _validate_ajax_csrf(request)
    await cpu_work(request, _refresh_photo_artifacts, request, slug, photo_enabled=False)
    return {"ok": True, "photo_enabled": False}


@router.post("/preview/{slug}/photo/remove")
async def remove_preview_photo(request: Request, slug: str):
    guard(request)
    limit_request(request)
    _validate_ajax_csrf(request)
    await cpu_work(request, _remove_and_refresh_photo, request, slug)
    return {"ok": True, "photo_enabled": False}


@router.post("/preview/{slug}/truth-lock")
async def set_resume_truth_lock(request: Request, slug: str, csrf_token: Annotated[str, Form()],
                                enabled: Annotated[Literal["on", "off"] | None, Form()] = None,
                                level: Annotated[float | None, Form(ge=0, le=1)] = None):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""),
                  request.app.state.settings.csrf_secret)
    if level is None:
        if enabled is None:
            raise HTTPException(422, 'Choose a Truth Lock level between 0 and 1.')
        level = 1.0 if enabled == 'on' else 0.0
    try:
        job, resume, _, metadata = request.app.state.storage.load_application(slug)
        if level > 0 and (truth_lock_level(metadata) == 0 or level == 1 and truth_lock_level(metadata) < 1):
            validator = FactValidator(request.app.state.profile, request.app.state.skills_bank,
                                      review_key=request.app.state.settings.csrf_secret)
            audit = validator.validate_manual_edit(resume, resume, job, allow_manual_skills=level < 1)
            blocking_warnings = [w for w in audit.warnings if not w.startswith('Skills are manually maintained')]
            if audit.issues or blocking_warnings:
                raise HTTPException(409, "Verify the manually edited claims in your profile or restore the generated CV before enabling Truth Lock.")
        request.app.state.storage.set_truth_lock(slug, level > 0, level=level)
    except (OSError, ValidationError, ValueError) as exc:
        raise HTTPException(404, "Resume not found") from exc
    return RedirectResponse(f"/edit/{slug}", status_code=303)


@router.get("/edit/{slug}", response_class=HTMLResponse)
async def edit_resume(request: Request, slug: str):
    guard(request)
    try:
        job, resume, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValidationError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    return request.app.state.templates.TemplateResponse(
        request=request, name="resume_edit.html",
        context=context(request, slug=slug, job=job, metadata=metadata, resume=resume,
                existing_warnings=FactValidator(request.app.state.profile, request.app.state.skills_bank, review_key=request.app.state.settings.csrf_secret).validate_manual_edit(resume, resume, job).warnings),
    )


def _regenerate_artifacts(
    request: Request,
    slug: str,
    job: JobRequest,
    resume: TailoredResume,
    *,
    template_name: str = "modern_sidebar",
    photo_enabled: bool = False,
    validated_edit=None,
) -> list[str]:
    metadata = request.app.state.storage.load_application(slug)[3]
    if validated_edit is None and truth_lock_level(metadata) < 1:
        validator = FactValidator(request.app.state.profile, request.app.state.skills_bank, review_key=request.app.state.settings.csrf_secret)
        validated_edit = check_edit(validator, resume, resume, job, slug, metadata)
        if validated_edit.issues:
            raise ValueError('Saved content requires source review before export.')
    result = validated_edit or FactValidator(request.app.state.profile, request.app.state.skills_bank, review_key=request.app.state.settings.csrf_secret).validate(resume, job, preserve_skills=True)
    layout_guide = request.app.state.reference_library.layout_guide()
    fitted_resume, layout_warnings = request.app.state.pdf_generator.fit_resume(
        result.resume, request.app.state.profile, layout_guide, template_name=template_name,
        job_text=f"{job.role}\n{job.job_description}",
    )
    from app.services.resume_export import prepare_resume
    fitted_resume = prepare_resume(fitted_resume, request.app.state.profile)
    if validated_edit is not None and fitted_resume != result.resume:
        raise ValueError("Resume layout: the selected layout would change saved content. Choose ATS Classic to preserve every edited section.")
    warnings = result.warnings + layout_warnings
    metadata = request.app.state.storage.load_application(slug)[3]
    modern_photo_preference = photo_enabled if template_name == "modern_sidebar" else metadata.get("modern_photo_enabled", metadata.get("photo_enabled", False))
    photo_enabled = bool(
        photo_enabled and template_name == "modern_sidebar" and request.app.state.profile_photo.exists()
    )
    folder = request.app.state.storage.application_folder(slug)
    with staged_artifacts(folder) as staged:
        request.app.state.pdf_generator.generate(
            fitted_resume, request.app.state.profile, staged / "resume.pdf", layout_guide,
            template_name=template_name, photo_enabled=photo_enabled,
        )
        request.app.state.docx_generator(
            fitted_resume, request.app.state.profile, staged / "resume.docx",
            photo_path=request.app.state.profile_photo.path, photo_enabled=photo_enabled,
            template_name=template_name,
        )
        commit_artifacts(folder, staged, lambda: request.app.state.storage.save_current_resume(
            slug, fitted_resume, warnings, template_name=template_name, photo_enabled=photo_enabled,
            truth_lock_warnings=result.warnings, layout_warnings=layout_warnings, modern_photo_enabled=modern_photo_preference,
        ))
    return warnings


@router.post("/edit/{slug}")
async def save_resume_edit(request: Request, slug: str):
    guard(request)
    limit_request(request)
    form = await request.form()
    validate_csrf(
        str(form.get("csrf_token", "")),
        request.cookies.get(request.app.state.settings.csrf_cookie_name, ""),
        request.app.state.settings.csrf_secret,
    )
    try:
        job, resume, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValidationError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    try:
        edited = apply_resume_edits(resume, form)
        template_name = str(form.get("template_name", "modern_sidebar"))
        if template_name not in {"modern_sidebar", "ats_classic"}:
            raise ValueError("Resume layout: unsupported selection. Choose Modern Sidebar or ATS Classic.")
        photo_enabled = form.get("photo_enabled") == "on"
        if edited == resume:
            # Presentation changes preserve the exact saved content, including legacy CVs.
            if template_name == "ats_classic":
                photo_enabled = metadata.get("modern_photo_enabled", metadata.get("photo_enabled", False))
            await cpu_work(request, _refresh_photo_artifacts, request, slug, photo_enabled=photo_enabled, template_name=template_name)
            return RedirectResponse(f"/preview/{slug}", status_code=303)
        validator = FactValidator(request.app.state.profile, request.app.state.skills_bank, review_key=request.app.state.settings.csrf_secret)
        checked = check_edit(validator, resume, edited, job, slug, metadata)
        if checked.issues:
            return request.app.state.templates.TemplateResponse(
                request=request, name="resume_edit.html", context=context(request, slug=slug, metadata=metadata, resume=edited,
                edit_issues=checked.issues, existing_warnings=checked.warnings,
                error="The fields below were not saved. Other saved content has not been overwritten."),
                status_code=422,
            )
        await cpu_work(request, _regenerate_artifacts,
            request,
            slug,
            job,
            checked.resume,
            template_name=template_name,
            photo_enabled=photo_enabled,
            validated_edit=checked,
        )
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    except (ValidationError, ValueError) as exc:
        return request.app.state.templates.TemplateResponse(
            request=request, name="resume_edit.html",
            context=context(
                request,
                slug=slug,
                metadata=metadata,
                resume=edited if "edited" in locals() else resume,
                error="Changes were not saved. Review the field or layout issue below.",
                edit_issues=([{ "field": ".".join(map(str, e["loc"])), "reason": e["msg"], "suggestion": "Correct this field and save again." } for e in exc.errors()] if isinstance(exc, ValidationError) else [{"field": "PDF/DOCX export or save", "reason": str(exc), "suggestion": "Choose ATS Classic for pagination/layout errors; otherwise correct the reported export issue and retry. Saved files remain unchanged."}]),
            ),
            status_code=422,
        )
    return RedirectResponse(f"/preview/{slug}", status_code=303)


@router.post("/reset/{slug}")
async def reset_resume(request: Request, slug: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        job, _, generated, metadata = request.app.state.storage.load_application(slug)
        await cpu_work(request, _regenerate_artifacts,
            request,
            slug,
            job,
            generated,
            template_name=metadata.get("template_name", "modern_sidebar"),
            photo_enabled=metadata.get("photo_enabled", False),
        )
    except (OSError, ValidationError, json.JSONDecodeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    return RedirectResponse(f"/preview/{slug}", status_code=303)


def _ready_cv_package(request: Request):
    settings = request.app.state.settings
    path = settings.data_dir / "cv-package.zip"
    if not settings.demo_mode and not path.is_symlink() and path.is_file():
        return path
    return None


@router.get("/api/cv-package", response_class=FileResponse)
async def download_cv_package(request: Request):
    guard(request)
    path = _ready_cv_package(request)
    if path is None:
        raise HTTPException(404, "CV package not found")
    return FileResponse(path, filename="cv-package.zip", media_type="application/zip",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/history", response_class=HTMLResponse)
async def history(request: Request):
    guard(request)
    from app.services.history_view import prepare_history
    rows, analyses, batches = prepare_history(request.app.state.storage,
        request.app.state.storage.history(), request.app.state.storage.analysis_history())
    return request.app.state.templates.TemplateResponse(
        request=request, name="history.html", context=context(request, rows=rows, analyses=analyses,
                                                             history_batches=batches, ready_cv_package=bool(_ready_cv_package(request)))
    )


@router.post("/preview/{slug}/version/{action}")
async def manage_cv_version(request: Request, slug: str, action: Literal['rename', 'duplicate'],
                            csrf_token: Annotated[str, Form()], cv_name: Annotated[str, Form()] = ''):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ''),
                  request.app.state.settings.csrf_secret)
    try:
        request.app.state.storage.load_application(slug)
        if action == 'rename':
            request.app.state.storage.rename_application(slug, cv_name)
        else:
            slug = request.app.state.storage.duplicate_application(slug)
    except FileNotFoundError as exc:
        raise HTTPException(404, 'Saved CV not found') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(f"{request.scope.get('root_path', '')}/preview/{slug}", status_code=303)


@router.post('/offers/{kind}/{identifier}/deadline')
async def update_offer_deadline(request: Request, kind: Literal['draft', 'application'], identifier: str,
                                csrf_token: Annotated[str, Form()],
                                offer_valid_until: Annotated[str, Form(max_length=10)] = ''):
    queue_control_guard(request, csrf_token)
    if request.app.state.settings.demo_mode:
        raise HTTPException(403, 'Offer metadata editing is disabled in the demo account')
    try:
        # The mutation middleware already owns the account lock and checks quota.
        await run_in_threadpool(request.app.state.storage.update_offer_deadline, kind, identifier, offer_valid_until)
    except FileNotFoundError as exc:
        raise HTTPException(404, 'Offer record not found') from exc
    except ValueError as exc:
        raise HTTPException(422, 'Use a valid YYYY-MM-DD date or leave the field blank for a job offer.') from exc
    target = f'/analysis/{identifier}' if kind == 'draft' else '/history'
    return RedirectResponse(request.scope.get('root_path', '') + target, status_code=303)


@router.post('/offers/{kind}/{identifier}/salary')
async def update_offer_salary(request: Request, kind: Literal['draft', 'application'], identifier: str,
                              csrf_token: Annotated[str, Form()],
                              salary_range: Annotated[str, Form(max_length=500)] = ''):
    queue_control_guard(request, csrf_token)
    if request.app.state.settings.demo_mode:
        raise HTTPException(403, 'Offer metadata editing is disabled in the demo account')
    try:
        await run_in_threadpool(request.app.state.storage.update_offer_salary, kind, identifier, salary_range)
    except FileNotFoundError as exc:
        raise HTTPException(404, 'Offer record not found') from exc
    except ValueError as exc:
        raise HTTPException(422, 'Enter up to 500 characters for a job offer.') from exc
    return RedirectResponse(request.scope.get('root_path', '') + '/history', status_code=303)


@router.post("/history/{slug}/delete")
async def delete_history_item(request: Request, slug: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        request.app.state.storage.delete_application(slug)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Generated CV not found") from exc
    return RedirectResponse("/history", status_code=303)


@router.post("/history/clear")
async def clear_history(request: Request, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    request.app.state.storage.clear_history()
    return RedirectResponse("/history", status_code=303)


@router.get("/references", response_class=HTMLResponse)
async def references(request: Request):
    guard(request)
    return request.app.state.templates.TemplateResponse(
        request=request, name="references.html", context=context(request, references=request.app.state.reference_library.list())
    )


@router.post("/references/upload", response_class=HTMLResponse)
async def upload_references(
    request: Request,
    files: Annotated[list[UploadFile], File()],
    csrf_token: Annotated[str, Form()],
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    errors = []
    for upload in files[:20]:
        try:
            content = await upload.read(request.app.state.settings.reference_cv_max_bytes + 1)
            await cpu_work(request, request.app.state.reference_library.upload, upload.filename or "reference", content)
        except ValueError as exc:
            errors.append(f"{upload.filename}: {exc}")
        finally:
            await upload.close()
    if errors:
        return request.app.state.templates.TemplateResponse(
            request=request, name="references.html",
            context=context(request, references=request.app.state.reference_library.list(), errors=errors),
            status_code=422,
        )
    return RedirectResponse("/references", status_code=303)


@router.post("/references/{reference_id}/remove")
async def remove_reference(request: Request, reference_id: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        request.app.state.reference_library.remove(reference_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reference CV not found") from exc
    return RedirectResponse("/references", status_code=303)


@router.get("/skills", response_class=HTMLResponse)
async def skills(request: Request):
    guard(request)
    groups: dict[str, list[VerifiedSkill]] = {}
    for skill in request.app.state.skills_bank.skills:
        groups.setdefault(skill.category, []).append(skill)
    return request.app.state.templates.TemplateResponse(request=request, name="skills.html", context=context(request, groups=groups))


@router.get("/skills/new", response_class=HTMLResponse)
async def new_skill(request: Request):
    guard(request)
    return request.app.state.templates.TemplateResponse(
        request=request, name="skill_form.html", context=context(request, skill=None, evidence_options=_evidence_options(request))
    )


@router.get("/skills/{skill_id}/edit", response_class=HTMLResponse)
async def edit_skill(request: Request, skill_id: str):
    guard(request)
    skill = request.app.state.skills_bank.get(skill_id)
    if not skill:
        raise HTTPException(status_code=404, detail="Skill not found")
    return request.app.state.templates.TemplateResponse(
        request=request, name="skill_form.html", context=context(request, skill=skill, evidence_options=_evidence_options(request))
    )


@router.post("/skills/save", response_class=HTMLResponse)
async def save_skill(request: Request):
    guard(request)
    limit_request(request)
    form = await request.form()
    validate_csrf(str(form.get("csrf_token", "")), request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    existing_id = str(form.get("existing_id", "")).strip()
    existing = request.app.state.skills_bank.get(existing_id) if existing_id else None
    try:
        skill = _skill_from_form(form, existing)
        request.app.state.skills_bank.update(existing.id, skill) if existing else request.app.state.skills_bank.add(skill)
    except (ValueError, ValidationError, KeyError) as exc:
        return request.app.state.templates.TemplateResponse(
            request=request, name="skill_form.html", context=context(request, skill=existing, evidence_options=_evidence_options(request), error=str(exc)),
            status_code=422,
        )
    return RedirectResponse("/skills", status_code=303)


@router.post("/skills/{skill_id}/toggle")
async def toggle_skill(request: Request, skill_id: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        request.app.state.skills_bank.toggle(skill_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Skill not found") from exc
    return RedirectResponse("/skills", status_code=303)


@router.post("/skills/{skill_id}/delete")
async def delete_skill(request: Request, skill_id: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        request.app.state.skills_bank.delete(skill_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Skill not found") from exc
    return RedirectResponse("/skills", status_code=303)


@router.get("/skills/{skill_id}/evidence", response_class=HTMLResponse)
async def skill_evidence(request: Request, skill_id: str):
    guard(request)
    skill = request.app.state.skills_bank.get(skill_id)
    if not skill:
        raise HTTPException(status_code=404, detail="Skill not found")
    return request.app.state.templates.TemplateResponse(
        request=request, name="skill_evidence.html", context=context(request, skill=skill, evidence_options=_evidence_options(request))
    )


@router.post("/skills/{skill_id}/evidence")
async def add_skill_evidence(request: Request, skill_id: str):
    guard(request)
    limit_request(request)
    form = await request.form()
    validate_csrf(str(form.get("csrf_token", "")), request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        source_type = str(form.get("source_type", ""))
        if source_type == "manual_verified" and form.get("manual_confirm") != "on":
            raise ValueError("Manual verification must be explicitly confirmed.")
        request.app.state.skills_bank.add_evidence(skill_id, SkillEvidence(
            source_type=source_type, source_id=str(form.get("source_id", "")),
            description=str(form.get("description", "")),
        ))
    except (ValueError, ValidationError, KeyError) as exc:
        skill = request.app.state.skills_bank.get(skill_id)
        if not skill:
            raise HTTPException(status_code=404, detail="Skill not found") from exc
        return request.app.state.templates.TemplateResponse(
            request=request, name="skill_evidence.html", context=context(request, skill=skill, evidence_options=_evidence_options(request), error=str(exc)),
            status_code=422,
        )
    return RedirectResponse(f"/skills/{skill_id}/evidence", status_code=303)


@router.post("/skills/{skill_id}/evidence/{index}/remove")
async def remove_skill_evidence(request: Request, skill_id: str, index: int, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        request.app.state.skills_bank.remove_evidence(skill_id, index)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Evidence not found") from exc
    return RedirectResponse(f"/skills/{skill_id}/evidence", status_code=303)


@router.get("/profile", response_class=HTMLResponse)
async def candidate_profile(request: Request):
    guard(request)
    return request.app.state.templates.TemplateResponse(
        request=request, name="profile.html",
        context=context(
            request,
            has_photo=request.app.state.profile_photo.exists(),
            interests=request.app.state.profile.interests,
            personal=request.app.state.profile.personal,
            profile_import_enabled=hasattr(request.app.state, 'profile_imports'),
        ),
    )


@router.post("/profile/contact")
async def save_profile_contact(
    request: Request, email: Annotated[str, Form()], csrf_token: Annotated[str, Form()],
    secondary_email: Annotated[str | None, Form()] = None,
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    from email_validator import validate_email

    try:
        address = validate_email(email.strip(), check_deliverability=False).normalized
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter one valid email address.") from exc
    profile = request.app.state.profile
    changes = {"email": address}
    if "secondary_email" in await request.form():
        alternative = (secondary_email or "").strip()
        try:
            changes["secondary_email"] = validate_email(alternative, check_deliverability=False).normalized if alternative else ""
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter one valid alternative email address, or leave it empty.") from exc
    updated_profile = profile.model_copy(update={"personal": profile.personal.model_copy(update=changes)})
    if not request.app.state.profile_status.valid:
        from app.models.skills import SkillsDocument
        from app.services.profile_loader import load_profile_for_runtime
        from app.services.profile_pair import commit_pair, locked_pair, read_pair

        directory = request.app.state.settings.data_dir
        with locked_pair(directory):
            before = read_pair(directory)
            if any(value is not None for value in before):
                raise HTTPException(409, 'The profile was created in another request.')
            commit_pair(directory, before, [updated_profile.model_dump_json().encode(),
                                            SkillsDocument(skills=[]).model_dump_json().encode()])
            request.app.state.profile_status = load_profile_for_runtime(request.app.state.settings)[1]
    else:
        save_master_profile(updated_profile, request.app.state.settings)
    request.app.state.profile = updated_profile
    request.app.state.skills_bank.profile = updated_profile
    request.app.state.skills_bank.catalog = FactCatalog(updated_profile)
    return RedirectResponse(f"{request.scope.get('root_path', '')}/profile", status_code=303)


@router.post("/profile/interests/add")
async def add_interest(
    request: Request,
    name: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    category: Annotated[str, Form()] = "General",
    allowed_in_cv: Annotated[str | None, Form()] = None,
    enabled: Annotated[str | None, Form()] = None,
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    name = name.strip()
    if not name:
        return RedirectResponse("/profile", status_code=303)
    interest_id = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or f"interest_{len(request.app.state.profile.interests) + 1}"
    profile = request.app.state.profile
    if not any(i.id == interest_id for i in profile.interests):
        new_interest = Interest(
            id=interest_id,
            name=name,
            category=category.strip() or "General",
            verified=True,
            allowed_in_cv=allowed_in_cv == "on" or allowed_in_cv is True,
            enabled=enabled == "on" or enabled is True,
        )
        updated_interests = [*profile.interests, new_interest]
        updated_profile = profile.model_copy(update={"interests": updated_interests})
        save_master_profile(updated_profile, request.app.state.settings)
        request.app.state.profile = updated_profile
        if hasattr(request.app.state, "skills_bank"):
            request.app.state.skills_bank.profile = updated_profile
            request.app.state.skills_bank.catalog = FactCatalog(updated_profile)
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/interests/{interest_id}/toggle")
async def toggle_interest(request: Request, interest_id: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    profile = request.app.state.profile
    updated_interests = []
    found = False
    for item in profile.interests:
        if item.id == interest_id:
            updated_interests.append(item.model_copy(update={"enabled": not item.enabled}))
            found = True
        else:
            updated_interests.append(item)
    if found:
        updated_profile = profile.model_copy(update={"interests": updated_interests})
        save_master_profile(updated_profile, request.app.state.settings)
        request.app.state.profile = updated_profile
        if hasattr(request.app.state, "skills_bank"):
            request.app.state.skills_bank.profile = updated_profile
            request.app.state.skills_bank.catalog = FactCatalog(updated_profile)
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/interests/{interest_id}/delete")
async def delete_interest(request: Request, interest_id: str, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    profile = request.app.state.profile
    updated_interests = [item for item in profile.interests if item.id != interest_id]
    if len(updated_interests) != len(profile.interests):
        updated_profile = profile.model_copy(update={"interests": updated_interests})
        save_master_profile(updated_profile, request.app.state.settings)
        request.app.state.profile = updated_profile
        if hasattr(request.app.state, "skills_bank"):
            request.app.state.skills_bank.profile = updated_profile
            request.app.state.skills_bank.catalog = FactCatalog(updated_profile)
    return RedirectResponse("/profile", status_code=303)


@router.get("/profile/photo/content")
async def profile_photo_content(request: Request):
    guard(request)
    if not request.app.state.profile_photo.exists():
        raise HTTPException(status_code=404, detail="Profile photo not found")
    return FileResponse(
        request.app.state.profile_photo.path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/profile/photo", response_class=HTMLResponse)
async def upload_profile_photo(
    request: Request,
    photo: Annotated[UploadFile, File()],
    csrf_token: Annotated[str, Form()],
    crop_x: Annotated[int, Form()] = 50,
    crop_y: Annotated[int, Form()] = 50,
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    try:
        content = await photo.read(request.app.state.settings.profile_photo_max_bytes + 1)
        await cpu_work(request, request.app.state.profile_photo.save,
            photo.filename or "photo",
            photo.content_type or "",
            content,
            crop_x,
            crop_y,
        )
    except ProfilePhotoError as exc:
        return request.app.state.templates.TemplateResponse(
            request=request, name="profile.html",
            context=context(request, has_photo=request.app.state.profile_photo.exists(), error=str(exc)),
            status_code=422,
        )
    finally:
        await photo.close()
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/photo/remove")
async def remove_profile_photo(request: Request, csrf_token: Annotated[str, Form()]):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    request.app.state.profile_photo.remove()
    return RedirectResponse("/profile", status_code=303)


@router.get("/account/password", response_class=HTMLResponse)
async def password_form(request: Request):
    guard(request)
    return request.app.state.templates.TemplateResponse(request=request, name="password.html", context=context(request))


@router.post("/account/password", response_class=HTMLResponse)
async def change_password(
    request: Request,
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    repeat_password: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
):
    guard(request)
    form = await request.form()
    if any(len(form.getlist(field)) != 1 for field in ("current_password", "new_password", "repeat_password", "csrf_token")):
        raise HTTPException(400, "Duplicate or missing authentication fields")
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    if new_password != repeat_password:
        return request.app.state.templates.TemplateResponse(
            request=request, name="password.html", context=context(request, error="The new passwords do not match."), status_code=422
        )
    try:
        if request.app.state.auth_slots.locked():
            raise HTTPException(429, "Authentication is busy. Try again shortly.")
        async with request.app.state.auth_slots:
            changed = await run_in_threadpool(request.app.state.auth_store.change_password, current_password, new_password)
    except ValueError as exc:
        return request.app.state.templates.TemplateResponse(
            request=request, name="password.html", context=context(request, error=str(exc)), status_code=422
        )
    if not changed:
        return request.app.state.templates.TemplateResponse(
            request=request, name="password.html", context=context(request, error="The current password is incorrect."), status_code=403
        )
    request.app.state.sessions.revoke(request.session.get("id", ""))
    request.session.clear()
    logger.info("Password changed", extra={"stage": "password_change"})
    return request.app.state.templates.TemplateResponse(request=request, name="password_changed.html", context=context(request))


@router.post('/preview/{slug}/summary/confirm')
async def confirm_saved_summary(request: Request, slug: str,
                                summary_confirmed: Annotated[str, Form()] = '', summary_token: Annotated[str, Form()] = ''):
    guard(request)
    try:
        _, resume, _, _ = request.app.state.storage.load_application(slug)
    except (OSError, ValidationError, ValueError) as exc:
        raise HTTPException(404, 'Resume not found') from exc
    review = summary_review(resume, request.app.state.profile, request.app.state.settings.csrf_secret,
        account_context(request.app.state.auth_store.username, 'saved', slug))
    require_confirmation(review, summary_confirmed, summary_token)
    request.app.state.storage.confirm_summary(slug, review['token'])
    return RedirectResponse(f'/preview/{slug}', status_code=303)


@router.get("/download/{slug}/{kind}")
async def download(request: Request, slug: str, kind: str):
    return await _saved_download(request, slug, kind)


@router.post('/preview/{slug}/pdf-variants')
async def pdf_variants(request: Request, slug: str, csrf_token: Annotated[str, Form()]):
    """Render the saved text twice without switching the saved layout or photo."""
    guard(request)
    limit_request(request)
    state = request.app.state
    validate_csrf(csrf_token, request.cookies.get(state.settings.csrf_cookie_name, ''), state.settings.csrf_secret)
    try:
        _, resume, _, metadata = state.storage.load_application(slug)
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(404, 'Resume not found') from exc
    review = summary_review(resume, state.profile, state.settings.csrf_secret,
        account_context(state.auth_store.username, 'saved', slug), metadata.get('summary_confirmation', ''))
    require_confirmation(review, '', '')
    from app.services.draft_export import render_pdf_variants
    try:
        archive = await cpu_work(request, render_pdf_variants, state, resume, metadata)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(archive, media_type='application/zip', headers={
        'Cache-Control': 'no-store', 'Content-Disposition': 'attachment; filename="cv-variants.zip"'})


@router.get('/html-preview/{slug}', response_class=HTMLResponse)
async def html_preview(request: Request, slug: str):
    return await _saved_download(request, slug, 'html', inline=True)


async def _saved_download(request: Request, slug: str, kind: str, *, inline=False):
    guard(request)
    filename = {"pdf": "resume.pdf", "docx": "resume.docx"}.get(kind)
    if not filename and kind not in {'html', 'zip'}:
        raise HTTPException(status_code=404)
    try:
        path = request.app.state.storage.artifact(slug, filename) if filename else None
        _, resume, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(status_code=404, detail="File not found") from exc
    review = summary_review(resume, request.app.state.profile, request.app.state.settings.csrf_secret,
        account_context(request.app.state.auth_store.username, 'saved', slug), metadata.get('summary_confirmation', ''))
    if review['required'] and 'text/html' in request.headers.get('accept', ''):
        return RedirectResponse(f'/preview/{slug}#summary-review', status_code=303)
    require_confirmation(review, '', '')
    if kind in {'html', 'zip'}:
        from app.services.html_resume import html_resume_zip, render_html_resume
        storage = request.app.state.storage
        download_name = storage.download_filename(slug, kind, metadata)
        options = {'generator': request.app.state.pdf_generator,
                   'template_name': metadata.get('template_name', 'modern_sidebar'),
                   'layout_guide': metadata.get('layout_guide'),
                   'photo_enabled': metadata.get('photo_enabled', request.app.state.profile_photo.exists())}
        try:
            if kind == 'zip':
                content = await cpu_work(request, html_resume_zip, resume, request.app.state.profile, **options)
            else:
                content = (await cpu_work(request, render_html_resume, resume, request.app.state.profile, **options)).encode('utf-8')
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # The normal response middleware also applies CSP and frame protection.
        headers = {'Cache-Control': 'private, no-store, no-transform', 'X-Content-Type-Options': 'nosniff'}
        if not inline:
            headers['Content-Disposition'] = f'attachment; filename="{download_name}"'
        # Binary attachment transport prevents CDN HTML/email/script rewriting.
        media_type = 'text/html; charset=utf-8' if inline else 'application/octet-stream' if kind == 'html' else 'application/zip'
        return Response(content, media_type=media_type,
                        headers=headers)
    media_type = (
        "application/pdf"
        if kind == "pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    download_name = request.app.state.storage.download_filename(slug, kind, metadata)
    return FileResponse(path, media_type=media_type, filename=download_name)


@router.get("/health")
async def health(request: Request):
    return {"status": "ok"}


@router.get("/health/profile")
async def profile_health(request: Request):
    return {"status": "ok", **request.app.state.profile_status.public()}


@router.get("/health/skills")
async def skills_health(request: Request):
    return {"status": "ok", **request.app.state.skills_status.public()}


@router.get("/health/provider")
async def provider_health(request: Request):
    try:
        return await request.app.state.provider.health()
    except AIProviderError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/compare", response_class=HTMLResponse)
async def compare_view(
    request: Request,
    draft_id: str | None = None,
    task_id: str | None = None,
):
    guard(request)
    if task_id:
        task = request.app.state.task_manager.get_task(task_id)
        if task:
            if task.status == TaskStatus.COMPLETED and task.result:
                job = JobRequest.model_validate(task.result["job"])
                results = task.result["results"]
                return request.app.state.templates.TemplateResponse(
                    request=request, name="compare.html",
                    context=context(request, job=job, results=results, task_id=task_id, token_usage=task.token_usage),
                )
            if task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING):
                return request.app.state.templates.TemplateResponse(
                    request=request, name="task_progress.html",
                    context=context(request, task=task),
                )
            if task.status == TaskStatus.FAILED:
                return request.app.state.templates.TemplateResponse(
                    request=request, name="compare.html",
                    context=context(request, error=task.error, job=None, results=None),
                )

    job = None
    if draft_id:
        try:
            job, _ = request.app.state.storage.load_draft(draft_id)
        except Exception:
            job = None
    return request.app.state.templates.TemplateResponse(
        request=request, name="compare.html",
        context=context(request, draft_id=draft_id, job=job, results=None),
    )


@router.post("/compare")
async def run_compare(
    request: Request,
    company: Annotated[str, Form()],
    role: Annotated[str, Form()],
    job_description: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    recruitment_notice: Annotated[str, Form(max_length=3000)] = "",
    job_url: Annotated[str, Form()] = "",
):
    guard(request)
    limit_request(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    if len(job_description) > request.app.state.settings.max_job_description_chars:
        raise HTTPException(status_code=413, detail="Job description is too long")
    try:
        job = JobRequest(company=company, role=role, job_url=job_url or None, job_description=job_description,
                         recruitment_notice=recruitment_notice)
    except ValidationError:
        return request.app.state.templates.TemplateResponse(
            request=request, name="compare.html",
            context=context(request, error="Check form fields and provide a complete job description.", job=None, results=None),
            status_code=422,
        )

    if job.recruitment_notice and (await request.form()).get('policy_reviewed') != 'on':
        raise HTTPException(409, 'Review employer restrictions before comparing AI models.')
    # Idempotency check to prevent duplicate comparison runs
    key = compute_idempotency_key(
        "compare",
        company=company.strip(),
        role=role.strip(),
        job_description=job_description.strip(),
    )

    task = await run_in_threadpool(request.app.state.task_manager.find_active_by_idempotency_key, key)
    if not task:
        task = request.app.state.task_manager.create_task(
            kind=TaskKind.COMPARE,
            payload={"job": job.model_dump(mode="json")},
            idempotency_key=key,
        )

    accept = request.headers.get("accept", "")
    is_xhr = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if "application/json" in accept or is_xhr:
        return JSONResponse(
            status_code=202,
            content={
                "task_id": task.task_id,
                "status": task.status.value,
                "status_url": f"/tasks/{task.task_id}",
                "view_url": f"/tasks/{task.task_id}/view",
            },
        )

    response = request.app.state.templates.TemplateResponse(
        request=request, name="task_progress.html",
        context=context(request, task=task),
        status_code=202,
    )
    response.headers["Location"] = f"/tasks/{task.task_id}/view"
    response.headers["X-Task-ID"] = task.task_id
    return response


@router.get("/diagnostics", response_class=HTMLResponse)
async def diagnostics_view(request: Request):
    guard(request)
    runs = request.app.state.diagnostics.list_runs() if hasattr(request.app.state, "diagnostics") else []
    try:
        health_info = await request.app.state.provider.health()
    except Exception as exc:
        health_info = {"status": "error", "error": str(exc)}
    return request.app.state.templates.TemplateResponse(
        request=request, name="diagnostics.html",
        context=context(request, runs=runs, health=health_info),
    )


@router.post("/diagnostics/clear")
async def clear_diagnostics(request: Request, csrf_token: Annotated[str, Form()]):
    guard(request)
    validate_csrf(csrf_token, request.cookies.get(request.app.state.settings.csrf_cookie_name, ""), request.app.state.settings.csrf_secret)
    if hasattr(request.app.state, "diagnostics"):
        request.app.state.diagnostics.clear()
    return RedirectResponse("/diagnostics", status_code=303)


@router.get("/cookies", response_class=HTMLResponse)
async def cookies_notice(request: Request):
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request, name="cookies.html", context=context(
            request, session_cookie_name=settings.session_cookie_name,
            csrf_cookie_name=settings.csrf_cookie_name,
            session_hours=settings.session_ttl_seconds / 3600,
        ),
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return request.app.state.templates.TemplateResponse(request=request, name="login.html", context=context(request))


@router.post("/login")
async def login(request: Request, username: Annotated[str, Form()], password: Annotated[str, Form()]):
    form = await request.form()
    if any(len(form.getlist(field)) != 1 for field in ("username", "password", "csrf_token")):
        raise HTTPException(400, "Duplicate or missing authentication fields")
    if len(username) > 150 or len(password) > 256:
        raise HTTPException(422, "Authentication fields are too long")
    if request.app.state.auth_slots.locked():
        raise HTTPException(429, "Authentication is busy. Try again shortly.")
    accounts = getattr(request.app.state, "accounts", {"owner": request.app})
    account, target = "owner", request.app
    for account_name, candidate in accounts.items():
        if secrets.compare_digest(username.encode(), candidate.state.auth_store.username.encode()):
            account, target = account_name, candidate
    async with request.app.state.auth_slots:
        credential = await run_in_threadpool(target.state.auth_store.verify_with_version, username, password)
    if credential is None:
        return request.app.state.templates.TemplateResponse(
            request=request, name="login.html", context=context(request, error="Invalid username or password."), status_code=401)
    for candidate in accounts.values():
        candidate.state.sessions.revoke(request.session.get("id", ""))
    token = target.state.sessions.create(credential)
    request.session.clear()
    request.session["id"] = token
    request.session["account"] = account
    request.session["csrf_token"] = new_csrf_token(target.state.settings.csrf_secret)
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
async def logout(request: Request):
    guard(request)
    request.app.state.sessions.revoke_all()
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@router.post("/settings/fallback")
async def set_fallback(request: Request, enabled: Annotated[str, Form()] = "off"):
    guard(request)
    request.app.state.provider.save_settings(enabled == "on")
    return RedirectResponse("/", status_code=303)


@router.post("/preview/{slug}/layout")
async def change_resume_layout(request: Request, slug: str,
                               template_name: Annotated[Literal["modern_sidebar", "ats_classic"], Form()]):
    guard(request)
    try:
        _, _, _, metadata = request.app.state.storage.load_application(slug)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Resume not found") from exc
    photo = metadata.get("modern_photo_enabled", metadata.get("photo_enabled", False))
    await cpu_work(request, _refresh_photo_artifacts, request, slug, photo_enabled=photo, template_name=template_name)
    return RedirectResponse(f"/preview/{slug}", status_code=303)
