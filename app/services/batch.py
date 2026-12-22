"""Sequential, bounded batch orchestration; each offer retains a normal tailor task."""
import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

from app.models.batch import BatchRequest
from app.models.job import JobRequest
from app.models.job_search import JobOffer
from app.services.ai_provider import AIProviderError, DailyAIBudgetExceeded
from app.services.draft_export import export_draft
from app.services.job_mcp import MCPError
from app.services.ollama_analysis import OllamaAnalysisError
from app.services.task_manager import TaskKind, TaskRecord, TaskStatus

logger = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).isoformat()


async def _load_job_fields(state, url, search):
    if search is not None:
        # Use the same full-description recovery and country/expiry checks
        # as the single-offer handoff, without a temporary import-cache key.
        offer = JobOffer.model_validate(search['offers'][url])
        try:
            values = await state.job_search.resolve_offer(
                offer, state.job_extractor, state.settings.max_job_description_chars, work_country=search['work_country'])
        except MCPError as exc:
            return {}, exc
        if values.pop('offer_manual_description'):
            return values, 'A complete job description could not be recovered. Open the offer and paste it into New match.'
        values['company'] = values['company'] or 'Unknown company'
        return values, None
    extracted = await state.job_extractor.extract(url)
    expiry = extracted.offer_valid_until.isoformat() if extracted.offer_valid_until else None
    if extracted.extraction_method == 'manual_required':
        return {'offer_valid_until': expiry}, extracted.failure_reason or 'description_unavailable'
    return {'company': extracted.company or 'Unknown company', 'role': extracted.role or 'Job offer',
            'job_url': url, 'job_description': extracted.job_description,
            'recruitment_notice': getattr(extracted, 'recruitment_notice', ''), 'offer_valid_until': expiry}, None


async def run_batch(manager, task, state):
    spec = BatchRequest.model_validate(task.payload['batch'])
    search = task.payload.get('job_search')
    redirect_url = f'/tasks/{task.task_id}/view' if search is not None else '/history'
    items = [{'url': url, 'status': 'queued'} for url in spec.urls]

    def persist():
        current = manager.get_task(task.task_id) or task
        current.result = {'items': items, 'history_url': '/history', 'redirect_url': redirect_url}
        manager._save_task(current)

    persist()
    for index, item in enumerate(items):
        if manager.batch_cancel_requested(task.task_id):
            break
        child = None
        item['status'] = 'running'
        manager.update_task_progress(task.task_id, f'Offer {index + 1}/{len(items)}', int(index / len(items) * 100))
        persist()
        try:
            async with asyncio.timeout(manager.budget_seconds):
                state.resource_budget.check_disk()
                fields, import_error = await _load_job_fields(state, item['url'], search)
                if manager.batch_cancel_requested(task.task_id):
                    item.update(status='cancelled', error_code='batch_cancelled',
                                error='Not analyzed: batch cancellation requested during offer extraction.')
                    break
                item['offer_valid_until'] = fields.get('offer_valid_until') or None
                if import_error is not None:
                    # Offers blocked by expiry or country checks should not
                    # prompt the user to bypass the check by pasting text.
                    item.update(status='failed' if isinstance(import_error, MCPError) else 'manual_required',
                                error=str(import_error))
                    continue
                job = JobRequest(**fields, tailoring_level=spec.tailoring_level)
                if job.recruitment_notice:
                    item.update(status='manual_required', error='AI restrictions: review the application rules manually.')
                    continue
                child = TaskRecord(task_id=uuid4().hex, kind=TaskKind.TAILOR,
                    idempotency_key=f'batch:{task.task_id}:{index}', status=TaskStatus.RUNNING,
                    created_at=now(), started_at=now(), keep_history=True,
                    payload={'job': job.model_dump(mode='json'), 'llm_provider': spec.llm_provider,
                             'ollama_model': spec.ollama_model, 'ollama_context': spec.ollama_context,
                             'gemini_model': spec.gemini_model, 'allow_fallback': spec.allow_fallback})
                manager._save_task(child)
                item['task_id'] = child.task_id
                # Normal provider selection, validators, diagnostics, draft storage and token tracking.
                await manager._execute_task(child, state)
                child = manager.get_task(child.task_id)
                item.update(child.result)
                item['analysis_url'] = f"/analysis/{child.result['draft_id']}"
                item['status'] = 'draft_ready'
                persist()
                if spec.export:
                    try:
                        async with state.resource_budget.mutation_slots:
                            slug = await export_draft(state, child.result['draft_id'], template_name=spec.template_name,
                                                      require_reliable_analysis=True)
                        item.update(status='completed', slug=slug, preview_url=f'/preview/{slug}',
                                    pdf_url=f'/download/{slug}/pdf', docx_url=f'/download/{slug}/docx')
                    except (ValueError, HTTPException) as exc:
                        # Never auto-confirm an AI summary or weaken Truth Lock/layout checks.
                        item.update(status='review_required', error=str(exc.detail) if isinstance(exc, HTTPException) else str(exc))
        except asyncio.CancelledError:
            item.update(status='failed', error='Processing interrupted; saved results remain available.')
            raise
        except DailyAIBudgetExceeded as exc:
            retry_after = exc.retry_after_seconds
            message = 'Daily AI call limit reached. Processing stopped; retry after the 00:00 UTC reset.'
            item.update(status='failed', error=message, error_code='daily_ai_budget', retry_after_seconds=retry_after)
            if child and not item.get('draft_id'):
                child = manager.get_task(child.task_id) or child
                child.status = TaskStatus.FAILED
                child.completed_at = now()
                child.error = message
                child.error_status_code = 429
                child.stage = 'Daily AI call limit reached'
                manager._save_task(child)
            # Do not fetch more offers or create doomed child tasks after the
            # shared daily budget is exhausted. Preserve every input URL and
            # completed result so only unprocessed offers need resubmission.
            for pending in items[index + 1:]:
                pending.update(status='failed', error='Not started: daily AI call limit reached. Retry after the 00:00 UTC reset.',
                               error_code='daily_ai_budget', retry_after_seconds=retry_after)
            break
        except AIProviderError as exc:
            validation = isinstance(exc, OllamaAnalysisError) and exc.kind in {'coverage', 'evidence'}
            message = ('Analysis could not be validated against the source and candidate evidence. Review diagnostics before retrying.'
                       if validation else 'AI provider processing failed. Review diagnostics before retrying.')
            item.update(status='failed', error=message,
                        error_code='analysis_validation' if validation else 'provider_error')
            if child and not item.get('draft_id'):
                child = manager.get_task(child.task_id) or child
                child.status = TaskStatus.FAILED
                child.completed_at = now()
                child.error = message
                child.error_status_code = 502
                child.stage = 'Analysis validation failed' if validation else 'AI provider failed'
                manager._save_task(child)
        except Exception as exc:
            logger.warning('Batch %s item %s failed (%s)', task.task_id, index, type(exc).__name__)
            message = ('Offer execution deadline exceeded; retry this URL.' if isinstance(exc, TimeoutError)
                       else 'Offer processing failed; retry this URL or inspect its saved analysis.')
            item.update(status='failed', error=message)
            if child and not item.get('draft_id'):
                child = manager.get_task(child.task_id) or child
                child.status = TaskStatus.FAILED
                child.completed_at = now()
                child.error = item['error']
                manager._save_task(child)
        finally:
            if child:
                current_child = manager.get_task(child.task_id) or child
                if current_child.status == TaskStatus.RUNNING:
                    current_child.status = TaskStatus.FAILED
                    current_child.completed_at = now()
                    current_child.error = item.get('error', 'Processing interrupted')
                    manager._save_task(current_child)
            persist()
    current = manager.get_task(task.task_id) or task
    cancelled = manager.batch_cancel_requested(task.task_id)
    if cancelled:
        for pending in items:
            if pending['status'] == 'queued':
                pending.update(status='cancelled', error_code='batch_cancelled',
                               error='Not started: batch cancelled by request.')
        current.result = {'items': items, 'history_url': '/history', 'redirect_url': redirect_url}
    current.status = TaskStatus.CANCELLED if cancelled else TaskStatus.COMPLETED
    current.stage = ('Batch cancelled — saved results kept' if cancelled
                     else 'Batch finished — inspect individual offer results')
    current.progress_percent = 100
    current.completed_at = now()
    current.execution_duration_seconds = round((datetime.now(timezone.utc) - datetime.fromisoformat(current.started_at)).total_seconds(), 2)
    manager._save_task(current)
