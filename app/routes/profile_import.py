import json
import secrets
from pathlib import Path
from typing import get_args

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import UploadFile

from app.models.candidate import CandidateProfile, Personal
from app.models.profile_import import ProfileImportDraft, ProfileImportItem
from app.models.skills import SkillLevel, SkillsDocument
from app.routes.web import context, guard
from app.services.job_providers import web_url
from app.services.profile_import import PROVIDERS
from app.services.profile_import_extract import MAX_TEXT
from app.services.profile_import_merge import merge
from app.services.profile_loader import load_profile_for_runtime
from app.services.profile_pair import commit_pair, locked_pair, read_pair, revision
from app.services.skills_bank import SkillsBank
from app.services.task_manager import TaskKind, TaskStatus

router = APIRouter(prefix='/profile/import')


def state(request):
    guard(request)
    app = request.app.state
    if not app.settings.profile_onboarding_enabled or app.settings.demo_mode:
        raise HTTPException(403, 'Profile import is disabled for this account.')
    return app


def page(request, mode, **values):
    return request.app.state.templates.TemplateResponse(
        request=request, name='profile_import.html', context=context(request, mode=mode, **values),
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )


def redirect(request, identifier=''):
    root = request.scope.get('root_path', '')
    return RedirectResponse(f'{root}/profile/import' + (f'/{identifier}' if identifier else ''), status_code=303)


def folder(app, identifier):
    try:
        return app.profile_imports.folder(identifier)
    except FileNotFoundError:
        raise HTTPException(404, 'Import not found or expired.') from None


def read(path, name):
    try:
        return json.loads((path / name).read_bytes())
    except FileNotFoundError:
        raise HTTPException(409, 'This import step is no longer available. Reload the page.') from None


def baseline(values):
    profile, skills = values
    return (CandidateProfile.model_validate_json(profile) if profile else CandidateProfile(personal=Personal()),
            SkillsDocument.model_validate_json(skills) if skills else SkillsDocument(skills=[]))


def counts(profile, bank):
    return {'Experience': len(profile.experience), 'Education': len(profile.education), 'Projects': len(profile.projects),
            'Skills': len(bank.skills), 'Evidence links': sum(len(s.evidence) for s in bank.skills)}


def apply_decisions(app, values, draft, review, **kwargs):
    try:
        updated_items = []
        for item in draft.items:
            if item.id not in review['selected']:
                continue
            edit = review.get('edits', {}).get(item.id)
            if edit is not None and edit != item.value:
                # Corrections are user declarations, not text verified
                # against the uploaded document.
                data = item.model_dump() | {'value': edit, 'user_edited': True}
                item = ProfileImportItem.model_validate(data)
            if item.field in {'linkedin', 'github', 'website'}:
                address = item.value if '://' in item.value else 'https://' + item.value
                if web_url(address) is None:
                    raise ValueError('Invalid portfolio or contact URL.')
                item = item.model_copy(update={'value': address})
            updated_items.append(item)
        draft = draft.model_copy(update={'items': updated_items})
        profile, bank, conflicts, skipped = merge(
            *baseline(values), draft, set(review['selected']), review['levels'], **kwargs,
        )
        SkillsBank(app.settings.skills_path, profile, app.settings.profile_mode, document=bank)
    except ValueError:
        raise HTTPException(422, 'The selection cannot preserve the profile or its evidence. Review the selected fields.') from None
    return profile, bank, conflicts, skipped


def refresh(app):
    profile, status = load_profile_for_runtime(app.settings)
    SkillsBank.__init__(app.skills_bank, app.settings.skills_path, profile, app.settings.profile_mode,
                        document=SkillsDocument(skills=[]) if not status.valid else None)
    app.profile, app.profile_status, app.skills_status = profile, status, app.skills_bank.status


@router.get('')
async def start(request: Request):
    app = state(request)
    providers = [p for p in (app.provider.default_primary, 'ollama', 'gemini', 'mock')
                 if p in PROVIDERS and p in app.provider.providers]
    return page(request, 'start', providers=list(dict.fromkeys(providers)))


@router.post('')
async def upload(request: Request):
    app = state(request)
    form = await request.form()
    provider = str(form.get('provider', ''))
    if provider not in PROVIDERS or provider not in app.provider.providers:
        raise HTTPException(422, 'Select an available provider.')
    if provider != 'mock' and form.get('external_consent') != 'on':
        raise HTTPException(422, 'Confirm where your CV text will be processed.')
    text = str(form.get('pasted_cv', '')).strip()
    file = form.get('cv_file')
    suffix = '.txt'
    if text:
        if len(text) > MAX_TEXT or (isinstance(file, UploadFile) and file.filename):
            raise HTTPException(422, 'Provide one file or paste up to 48,000 characters, not both.')
        content = text.encode('utf-8')
    elif isinstance(file, UploadFile) and file.filename:
        suffix = Path(file.filename).suffix.casefold()
        if suffix not in {'.pdf', '.docx', '.txt'}:
            raise HTTPException(422, 'Choose a PDF, DOCX or TXT file.')
        size = min(app.settings.reference_cv_max_bytes, 10_000_000)
        content = await file.read(size + 1)
        if not content or len(content) > size:
            raise HTTPException(422, 'This file is empty or exceeds the CV size limit.')
    else:
        raise HTTPException(422, 'Choose a file or paste your CV.')
    identifier = app.profile_imports.create(content)
    try:
        task = app.task_manager.create_task(TaskKind.PROFILE_IMPORT,
            {'import_id': identifier, 'provider': provider, 'suffix': suffix}, identifier)
        app.profile_imports.save(identifier, 'task.json', {'id': task.task_id})
    except BaseException:
        app.profile_imports.delete(identifier)
        raise
    return redirect(request, identifier)


@router.get('/manual')
async def manual(request: Request):
    app = state(request)
    if app.profile_status.valid:
        return RedirectResponse('/profile', status_code=303)
    return page(request, 'manual')


@router.post('/manual')
async def create_manual(request: Request):
    app = state(request)
    form = await request.form()
    name = str(form.get('name', '')).strip()
    summary = str(form.get('summary', '')).strip()
    if not name or len(name) > 150 or len(summary) > 2000:
        raise HTTPException(422, 'Enter a name and optionally a short summary.')
    profile = CandidateProfile(personal=Personal(name=name), summary_facts=[summary] if summary else [])
    directory = app.settings.data_dir
    with locked_pair(directory):
        before = read_pair(directory)
        if any(value is not None for value in before):
            raise HTTPException(409, 'The profile was already created.')
        commit_pair(directory, before, [profile.model_dump_json().encode(), SkillsDocument(skills=[]).model_dump_json().encode()])
        refresh(app)
    return RedirectResponse('/profile', status_code=303)


@router.get('/{identifier}')
async def detail(request: Request, identifier: str):
    app = state(request)
    path = folder(app, identifier)
    if (path / 'undo.json').exists():
        record = read(path, 'undo.json')
        with locked_pair(app.settings.data_dir):
            if tuple(record['after']) != revision(read_pair(app.settings.data_dir)) and (path / 'draft.json').exists():
                # Recovery rolled back an interrupted commit rather than
                # misleading the browser into showing a completed import.
                (path / 'undo.json').unlink()
            else:
                return page(request, 'ready', identifier=identifier, counts=record['counts'])
    if (path / 'draft.json').exists():
        draft = ProfileImportDraft.model_validate(read(path, 'draft.json'))
        return page(request, 'review', identifier=identifier, draft=draft)
    task = app.task_manager.get_task(read(path, 'task.json')['id'])
    if not task:
        raise HTTPException(410, 'This task has expired. Start a new import.')
    return page(request, 'status', identifier=identifier, task=task)


@router.post('/{identifier}/preview')
async def preview(request: Request, identifier: str):
    app = state(request)
    path = folder(app, identifier)
    if (path / 'undo.json').exists():
        raise HTTPException(409, 'This import is already confirmed.')
    form = await request.form()
    draft = ProfileImportDraft.model_validate(read(path, 'draft.json'))
    known = {item.id: item for item in draft.items}
    selected = list(dict.fromkeys(str(i) for i in form.getlist('selected')))
    if not selected or set(selected) - known.keys():
        raise HTTPException(422, 'Select at least one fact from this draft.')
    levels = {i: str(form.get(f'level_{i}')) for i in selected
              if known[i].section in {'skill', 'language'} and form.get(f'level_{i}')}
    if set(levels.values()) - set(get_args(SkillLevel)):
        raise HTTPException(422, 'Choose a supported skill level.')
    edits = {i: str(form.get(f'edit_{i}')).strip() for i in selected
             if form.get(f'edit_{i}') and str(form.get(f'edit_{i}')).strip() != known[i].value}
    directory = app.settings.data_dir
    with locked_pair(directory):
        values = read_pair(directory)
        review = {'selected': selected, 'levels': levels, 'edits': edits,
                  'revision': revision(values), 'token': secrets.token_urlsafe(24)}
        profile, bank, conflicts, skipped = apply_decisions(app, values, draft, review)
        review['conflicts'] = [conflict['id'] for conflict in conflicts]
        app.profile_imports.save(identifier, 'review.json', review)
    return page(request, 'preview', identifier=identifier, conflicts=conflicts, skipped=skipped,
                edits=[(known[i].field, known[i].value, value) for i, value in edits.items()],
                counts=counts(profile, bank), review_token=review['token'])


@router.post('/{identifier}/confirm')
async def confirm(request: Request, identifier: str):
    app = state(request)
    path = folder(app, identifier)
    form = await request.form()
    review = read(path, 'review.json')
    if not secrets.compare_digest(str(form.get('review_token', '')), review['token']):
        raise HTTPException(409, 'This preview has changed. Generate a new preview.')
    use, keep = set(), set()
    for item in review['conflicts']:
        decision = form.get(f'resolve_{item}')
        if decision not in {'use', 'keep'}:
            raise HTTPException(422, 'Resolve all conflicts before confirming.')
        (use if decision == 'use' else keep).add(item)
    draft = ProfileImportDraft.model_validate(read(path, 'draft.json'))
    directory = app.settings.data_dir
    with locked_pair(directory):
        before = read_pair(directory)
        if tuple(review['revision']) != revision(before) or (path / 'undo.json').exists():
            raise HTTPException(409, 'The profile changed since preview. Review the import again.')
        profile, bank, conflicts, skipped = apply_decisions(app, before, draft, review, replacements=use, keep=keep)
        if conflicts:
            raise HTTPException(409, 'New conflicts found. Generate a new preview.')
        after = [obj.model_dump_json(indent=2).encode() + b'\n' for obj in (profile, bank)]
        if not profile.personal.name.strip() and not (profile.experience or profile.education or profile.projects or bank.skills):
            raise HTTPException(422, 'Select at least one profile entry or confirmed skill.')
        app.profile_imports.save(identifier, 'undo.json', {
            'before': [v.hex() if v is not None else None for v in before],
            'after': revision(after),
            'counts': counts(profile, bank) | {'Needs additional review': len(skipped) + sum(
                item.requires_review and item.id not in review['selected'] for item in draft.items
            )},
        })
        try:
            commit_pair(directory, before, after)
        except Exception:
            (path / 'undo.json').unlink(missing_ok=True)
            raise
        refresh(app)
        for name in ('draft.json', 'review.json'):
            (path / name).unlink(missing_ok=True)
    return redirect(request, identifier)


@router.post('/{identifier}/undo')
async def undo(request: Request, identifier: str):
    app = state(request)
    path = folder(app, identifier)
    record = read(path, 'undo.json')
    directory = app.settings.data_dir
    with locked_pair(directory):
        before = read_pair(directory)
        if tuple(record['after']) != revision(before):
            raise HTTPException(409, 'Later changes would be lost. This import cannot be safely undone.')
        commit_pair(directory, before, [bytes.fromhex(v) if v is not None else None for v in record['before']])
        refresh(app)
        app.profile_imports.delete(identifier)
    return redirect(request)


@router.post('/{identifier}/delete')
async def discard(request: Request, identifier: str):
    app = state(request)
    path = folder(app, identifier)
    task = app.task_manager.get_task(read(path, 'task.json')['id'])
    if task and task.status == TaskStatus.QUEUED:
        app.task_manager.reject_queued(task.task_id)
    app.profile_imports.delete(identifier)
    return redirect(request)
