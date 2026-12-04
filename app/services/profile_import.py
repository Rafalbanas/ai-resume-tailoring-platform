"""Private transient storage and queue handler for onboarding."""

import json
import re
import shutil
import time
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException

from app.services.ai_provider import AIProviderError, DailyAIBudgetExceeded
from app.services.processing import cpu_work_for_state, encoded, process
from app.services.profile_import_extract import extract_draft
from app.services.profile_pair import atomic_write

TTL = 24 * 3600
PROVIDERS = {'ollama', 'gemini', 'mock'}


class ImportStore:
    def __init__(self, path):
        self.root = path / '.profile-imports'
        self.root.mkdir(mode=0o700, exist_ok=True)

    def folder(self, identifier):
        if not re.fullmatch('[a-f0-9]{32}', identifier):
            raise FileNotFoundError
        path = self.root / identifier
        if path.is_symlink() or not path.is_dir() or time.time() - path.stat().st_mtime > TTL:
            raise FileNotFoundError
        return path

    def cleanup(self):
        for path in self.root.iterdir():
            if path.is_dir() and not path.is_symlink() and time.time() - path.stat().st_mtime > TTL:
                shutil.rmtree(path)

    def remove_interrupted_inputs(self):
        for path in self.root.iterdir():
            if path.is_dir() and not path.is_symlink():
                (path / 'input').unlink(missing_ok=True)

    def create(self, content):
        self.cleanup()
        if sum(1 for path in self.root.iterdir() if path.is_dir()) >= 12:
            raise HTTPException(429, 'Remove unused imports before starting another one.')
        identifier = uuid4().hex
        path = self.root / identifier
        path.mkdir(mode=0o700)
        atomic_write(path / 'input', content)
        return identifier

    def save(self, identifier, name, data):
        atomic_write(self.folder(identifier) / name, json.dumps(data, ensure_ascii=False).encode())

    def delete(self, identifier):
        shutil.rmtree(self.folder(identifier))


def decode_text(content):
    encoding = 'utf-16' if content.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        text = content.decode(encoding)
    except UnicodeError:
        raise ValueError('Save the text as UTF-8 or paste the CV text instead.') from None
    if any(ord(c) < 32 and c not in '\t\r\n' for c in text):
        raise ValueError('The file is not plain text.')
    return text


async def run_import(manager, task, state):
    from app.services.task_manager import TaskStatus

    payload = task.payload
    store = state.profile_imports
    identifier = payload['import_id']
    try:
        path = store.folder(identifier) / 'input'
    except FileNotFoundError:
        raise HTTPException(410, 'This import has expired or was deleted.') from None

    def stage(value):
        # A delete can occur while an isolated worker or model is running.
        # No resulting draft is persisted, and no subsequent calls start.
        store.folder(identifier)
        manager.update_task_progress(task.task_id, value, 0)

    async def extract_file(content):
        suffix = payload['suffix']
        if suffix == '.txt':
            return decode_text(content)
        if suffix == '.pdf' and not content.lstrip().startswith(b'%PDF-'):
            raise ValueError('The file is not a PDF.')
        if suffix == '.docx' and not content.startswith(b'PK\x03\x04'):
            raise ValueError('The file is not a DOCX.')
        return await cpu_work_for_state(state, process, 'reference', {'suffix': suffix, 'content': encoded(content)},
                                        timeout=20)

    try:
        stage('Extracting document text')
        started = time.monotonic()
        try:
            text = await extract_file(path.read_bytes())
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
            raise HTTPException(422, 'Could not extract readable text. Check the file format or paste the CV.') from None
        except (ValueError, OSError):
            raise HTTPException(422, 'Could not extract readable text. Check the file format or paste the CV.') from None
        extraction_time = time.monotonic() - started
        path.unlink(missing_ok=True)
        if not text.strip():
            raise HTTPException(422, 'No text layer was found. Paste the CV text instead; OCR was not run.')
        if len(text) > 48_000 or '\x00' in text or len(text.splitlines()) > 1600:
            raise HTTPException(422, 'Extracted text exceeds the import limit. Paste a shorter CV.') from None
        target = state.provider.providers.get(payload['provider'])
        if payload['provider'] not in PROVIDERS or not callable(getattr(target, 'extract_profile', None)):
            raise HTTPException(422, 'The selected provider is not available.')
        try:
            stage('Identifying experience and skills')
            draft = await extract_draft(text, identifier, target, stage)
        except (DailyAIBudgetExceeded, TimeoutError):
            raise
        except FileNotFoundError:
            raise
        except Exception:
            raise AIProviderError('Profile extraction failed with the selected provider. No fallback was used.') from None
        stage('Validating profile draft')
        store.save(identifier, 'draft.json', draft.model_dump(mode='json'))
        task = manager.get_task(task.task_id) or task
        task.status = TaskStatus.COMPLETED
        task.stage = 'Profile draft ready for review'
        task.progress_percent = 100
        task.completed_at = datetime.now(UTC).isoformat()
        task.result = {'redirect_url': f'/profile/import/{identifier}', 'extraction_seconds': round(extraction_time, 2),
                       'ai_seconds': round(draft.ai_seconds, 2), 'rejected': draft.rejected, 'calls': draft.calls}
        manager._save_task(task)
    except FileNotFoundError:
        current = manager.get_task(task.task_id) or task
        current.status = TaskStatus.CANCELLED
        current.stage = 'Import deleted'
        current.completed_at = datetime.now(UTC).isoformat()
        manager._save_task(current)
    finally:
        path.unlink(missing_ok=True)
