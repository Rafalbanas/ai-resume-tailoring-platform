import asyncio
import hashlib
import hmac
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.core.account_routing import AccountRoutingMiddleware
from app.core.auth_boundary import AuthBoundaryMiddleware, validate_auth_settings
from app.core.config import get_settings
from app.core.logging import configure_logging, request_id_var
from app.core.request_limits import RequestSizeMiddleware
from app.core.security import FixedWindowLimiter, new_csrf_token, validate_csrf
from app.routes.batches import router as batch_router
from app.routes.benchmarks import router as benchmark_router
from app.routes.custom_cvs import router as custom_cv_router
from app.routes.job_search import router as job_search_router
from app.routes.profile_import import router as profile_import_router
from app.routes.web import router
from app.services.auth_store import AuthStore
from app.services.diagnostics import DiagnosticLogStore
from app.services.docx_generator import generate_docx
from app.services.gemini_provider import GeminiProvider
from app.services.job_extractors import JobExtractorService
from app.services.job_search import JobSearchService
from app.services.job_search_storage import JobSearchStorage
from app.services.login_limiter import LoginLimiter
from app.services.mock_provider import MockAIProvider
from app.services.n8n_provider import N8NGeminiProvider
from app.services.ollama_provider import OllamaProvider
from app.services.pdf_generator import PDFGenerator
from app.services.processing import BROWSER_ENDPOINT, ENDPOINT, process
from app.services.profile_loader import load_profile_for_runtime
from app.services.profile_pair import locked_pair
from app.services.profile_photo import ProfilePhotoStore
from app.services.reference_cvs import ReferenceCVLibrary
from app.services.resilient_provider import ResilientAIProvider
from app.services.resource_budget import ResourceBudget
from app.services.session_store import SessionStore
from app.services.skills_bank import SkillsBank
from app.services.storage import Storage
from app.services.task_manager import TaskManager
from app.services.ui_language import ui_text

BASE_DIR = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def instance_lifespan(app: FastAPI):
    settings = getattr(app.state, "settings_override", None) or get_settings()
    validate_auth_settings(settings, shared_account=getattr(app.state, "shared_account", False))
    configure_logging()
    if settings.processing_url:
        processing_token = ENDPOINT.set((settings.processing_url, settings.processing_token))
        try:
            check = await run_in_threadpool(process, 'check', {}, timeout=10)
            if check != {'protocol': 1, 'network_blocked': True}:
                raise RuntimeError('The processing service did not pass its sandbox check')
        finally:
            ENDPOINT.reset(processing_token)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    from app.models.skills import SkillsDocument

    with locked_pair(settings.data_dir):
        profile, profile_status = load_profile_for_runtime(settings)
        bank = SkillsBank(settings.skills_path, profile, settings.profile_mode,
                          document=SkillsDocument(skills=[]) if not profile_status.valid else None)
    auth_store = AuthStore(settings.auth_file_path, settings.app_username, settings.app_password)
    auth_store.initialize()
    app.state.settings = settings
    if settings.profile_onboarding_enabled and not settings.demo_mode:
        from app.services.profile_import import ImportStore

        app.state.profile_imports = ImportStore(settings.data_dir)
        app.state.profile_imports.cleanup()
    app.state.resource_budget = ResourceBudget(settings.data_dir, daily_calls=settings.ai_daily_call_limit, disk_bytes=settings.storage_quota_bytes)
    app.state.profile = profile
    app.state.profile_status = profile_status
    app.state.skills_bank = bank
    app.state.skills_status = app.state.skills_bank.status
    app.state.auth_store = auth_store
    app.state.sessions = SessionStore(settings.data_dir / "sessions.sqlite3", settings.session_ttl_seconds)
    app.state.login_limiter = LoginLimiter(settings.data_dir / "sessions.sqlite3")
    app.state.auth_slots = asyncio.Semaphore(2)
    app.state.storage = Storage(settings.data_dir)
    app.state.reference_library = ReferenceCVLibrary(settings.reference_cvs_path, settings.reference_cv_max_bytes)
    processing_token = ENDPOINT.set((settings.processing_url, settings.processing_token))
    try:
        await run_in_threadpool(app.state.reference_library.refresh)
    finally:
        ENDPOINT.reset(processing_token)
    app.state.profile_photo = ProfilePhotoStore(settings.profile_photo_path, settings.profile_photo_max_bytes)
    app.state.job_extractor = JobExtractorService(settings)
    app.state.job_search = JobSearchService(settings)
    app.state.job_search_storage = JobSearchStorage(app.state.storage)
    app.state.templates = Jinja2Templates(directory=BASE_DIR / "templates")
    app.state.templates.env.filters["ui_text"] = ui_text
    app.state.pdf_generator = PDFGenerator(
        BASE_DIR / "templates", BASE_DIR / "static", settings.data_dir, app.state.profile_photo
    )
    app.state.docx_generator = generate_docx
    app.state.limiter = FixedWindowLimiter(settings.rate_limit_per_minute)
    app.state.diagnostics = DiagnosticLogStore(settings.data_dir)
    providers = {
        "mock": MockAIProvider(app.state.skills_bank),
        "ollama": OllamaProvider(
            settings, reference_library=app.state.reference_library, skills_bank=app.state.skills_bank
        ),
        "gemini": GeminiProvider(
            settings, reference_library=app.state.reference_library, skills_bank=app.state.skills_bank
        ),
    }
    if settings.n8n_webhook_url and settings.n8n_webhook_secret:
        providers["n8n"] = N8NGeminiProvider(settings, app.state.skills_bank)
    app.state.providers = providers
    for provider in providers.values():
        provider.resource_budget = app.state.resource_budget
    primary = settings.active_llm_provider
    if primary == "auto":
        primary = "ollama"
    if primary not in providers:
        raise RuntimeError("The selected AI provider is not configured; check its required settings.")
    fallback = settings.llm_fallback_provider
    app.state.provider = ResilientAIProvider(
        providers=providers,
        default_primary=primary,
        default_fallback=fallback if fallback in providers or fallback in {"none", ""} else "none",
        operation_budget_seconds=settings.llm_operation_budget_seconds,
    )
    app.state.provider.settings_path = settings.data_dir / "ai_settings.json"
    app.state.provider.load_settings()
    app.state.deployment_data_dir = settings.data_dir
    task_manager = TaskManager(settings.data_dir, budget_seconds=settings.llm_operation_budget_seconds, max_pending=settings.max_pending_tasks, auto_delete_history=settings.auto_delete_history)
    await task_manager.recover_on_startup()
    if hasattr(app.state, 'profile_imports'):
        app.state.profile_imports.remove_interrupted_inputs()
    task_manager.start_worker(app.state)
    app.state.task_manager = task_manager
    try:
        yield
    finally:
        task_manager.stop_worker()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with instance_lifespan(app):
        settings = app.state.settings
        if settings.demo_data_dir is None:
            yield
            return
        if settings.demo_mode or settings.app_root_path:
            raise RuntimeError("Shared login must be configured on the root private application")
        private_dir, demo_dir = settings.data_dir.resolve(), settings.demo_data_dir.resolve()
        if private_dir == demo_dir or private_dir in demo_dir.parents or demo_dir in private_dir.parents:
            raise RuntimeError("Private and demo data directories must be separate and non-overlapping")
        for relative in ("auth.json", "auth.lock", "master_profile.json", "skills.json", "sessions.sqlite3",
                         "ai_settings.json", "resource_usage.sqlite3", "generated", ".drafts", "reference_cvs", "tasks",
                         "profile_photo", ".diagnostics", "job-search.json", ".job-search.lock",
                         ".profile-imports", ".profile-pair.pending", ".profile-pair.lock"):
            candidate, private_file = demo_dir / relative, private_dir / relative
            if not candidate.resolve().is_relative_to(demo_dir):
                raise RuntimeError("Demo runtime files must remain inside the demo data directory")
            if candidate.exists() and private_file.exists() and candidate.samefile(private_file):
                raise RuntimeError("Private and demo runtime files must be different files")
        secret_file = settings.demo_csrf_secret_file or demo_dir / "csrf.secret"
        demo_settings = settings.model_copy(update={
            "data_dir": demo_dir, "demo_data_dir": None, "demo_mode": True,
            "profile_mode": "sample", "app_username": None, "app_password": None,
            "csrf_secret": secret_file.read_text().strip(),
            "ai_daily_call_limit": settings.demo_ai_daily_call_limit,
            "storage_quota_bytes": settings.demo_storage_quota_bytes,
            "processing_url": settings.demo_processing_url,
            "processing_token": settings.demo_processing_token,
            "browser_processing_url": settings.demo_browser_processing_url,
            "browser_processing_token": settings.demo_browser_processing_token,
            "bezrobocie_mcp_enabled": False,
            "bezrobocie_mcp_token": type(settings.bezrobocie_mcp_token)(""),
            "eldorado_mcp_enabled": False,
        })
        demo_settings._shared_account = True
        demo = create_app(demo_settings, shared_account=True)
        async with demo.router.lifespan_context(demo):
            demo.state.deployment_data_dir = app.state.deployment_data_dir
            if demo.state.auth_store.username == app.state.auth_store.username:
                raise RuntimeError("Private and demo login names must be different")
            if demo.state.sessions.path.samefile(app.state.sessions.path):
                raise RuntimeError("Private and demo session databases must be different files")
            demo.state.resource_budget.ai_slots = app.state.resource_budget.ai_slots
            demo.state.resource_budget.body_slots = app.state.resource_budget.body_slots
            demo.state.auth_slots = app.state.auth_slots
            demo.state.login_limiter = app.state.login_limiter
            app.state.accounts = {"owner": app, "demo": demo}
            try:
                yield
            finally:
                del app.state.accounts


GENERATION_WAIT_SECONDS = 180
GENERATION_BUSY = "Document exports are busy. Please try again shortly."


async def validate_mutation_body(request, settings):
    submitted = request.headers.get("X-CSRF-Token", "")
    if submitted:
        validate_csrf(submitted, request.cookies.get(settings.csrf_cookie_name, ''), settings.csrf_secret)
        if not secrets.compare_digest(submitted, request.session.get('csrf_token', '')):
            raise HTTPException(403, 'Invalid CSRF token')
    if not submitted and "form" in request.headers.get("content-type", ""):
        await request.body()
        max_fields = 800 if request.url.path.startswith(request.scope.get('root_path', '') + '/profile/import/') else 200
        async with request.form(max_files=20, max_fields=max_fields, max_part_size=262144) as form:
            submitted = str(form.get('csrf_token', ''))
            request.state.background_export = form.get('background_export') == 'true'
    validate_csrf(submitted, request.cookies.get(settings.csrf_cookie_name, ""), settings.csrf_secret)
    if not secrets.compare_digest(submitted, request.session.get("csrf_token", "")):
        raise HTTPException(403, "Invalid CSRF token")
    # Read under admission before FastAPI's form parser, which
    # otherwise masks receive-time limits as generic HTTP 400.
    await request.body()


async def request_context(request: Request, call_next):
    settings = request.app.state.settings
    processing_token = ENDPOINT.set((settings.processing_url, settings.processing_token))
    browser_token = BROWSER_ENDPOINT.set((settings.browser_processing_url, settings.browser_processing_token))
    request_id = uuid4().hex
    token = request_id_var.set(request_id)
    csrf = request.session.get("csrf_token", "")
    try:
        validate_csrf(csrf, csrf, settings.csrf_secret)
    except HTTPException:
        csrf = new_csrf_token(settings.csrf_secret)
        request.session["csrf_token"] = csrf
    request.state.csrf_token = csrf
    request.state.csp_nonce = secrets.token_urlsafe(18)
    admitted_body = False
    admitted_mutation = False
    admitted_generation = False
    generation = None
    try:
        path = request.url.path
        root_path = request.scope.get("root_path", "")
        if root_path and (path == root_path or path.startswith(root_path + "/")):
            path = path[len(root_path):] or "/"
        generation = re.fullmatch(r"/generate/([a-f0-9]{32})", path) if request.method == "POST" else None
        public = path in {"/login", "/health", "/cookies"} or path.startswith("/static/")
        credential = request.app.state.auth_store.credential_version if not public else ""
        request.state.authenticated = bool(not public and request.app.state.sessions.valid(
            request.session.get("id", ""), credential))
        if not public and not request.state.authenticated:
            json_endpoint = path.startswith(('/api/', '/health/', '/download/')) or path == '/queue/status' or re.fullmatch(r'/tasks/[a-f0-9]{32}', path)
            response = (RedirectResponse("/login", status_code=303) if request.method == "GET"
                         and not json_endpoint
                        else JSONResponse({"detail": "Authentication required"}, status_code=401))
        else:
            try:
                if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                    if path.rstrip('/') not in {'/login', '/logout', '/account/password'}:
                        request.app.state.limiter.check(request.client.host if request.client else 'unknown')
                        request.state.rate_checked = True
                    slots = request.app.state.resource_budget.body_slots
                    if generation:
                        # Generation has its own bounded pool of small forms, so
                        # queued exports do not occupy upload/body admission.
                        exports = request.app.state.resource_budget.generation_slots
                        if exports.locked():
                            raise HTTPException(429, GENERATION_BUSY)
                        await exports.acquire()
                        admitted_generation = True
                        await validate_mutation_body(request, settings)
                    elif path != '/logout':
                        if slots.locked():
                            raise HTTPException(429, 'Too many concurrent uploads or forms')
                        await slots.acquire()
                        admitted_body = True
                    # Queue admission/controls do not modify profile/artifacts.
                    # The export worker owns the mutation lock during CPU work;
                    # repeated admission and pause/reject must remain responsive.
                    scheduling = path.startswith('/queue/') or path in {'/api/v1/benchmarks', '/api/v1/batches', '/api/v1/batches/upload',
                                                                         '/job-search/search', '/job-search/select', '/job-search/generate',
                                                                         '/job-search/providers/test', '/api/v1/job-search'} or (
                        generation and getattr(request.state, 'background_export', False))
                    if not public and path != '/logout' and not scheduling:
                        mutations = request.app.state.resource_budget.mutation_slots
                        if generation:
                            try:
                                async with asyncio.timeout(GENERATION_WAIT_SECONDS):
                                    await mutations.acquire()
                            except TimeoutError as exc:
                                raise HTTPException(429, GENERATION_BUSY) from exc
                        else:
                            if mutations.locked():
                                raise HTTPException(429, 'An account update is already in progress')
                            await mutations.acquire()
                        admitted_mutation = True
                    # Deletions must stay available when an account is over quota.
                    if path not in {'/login', '/logout', '/account/password'} and not path.endswith(('/delete', '/remove', '/clear')):
                        await run_in_threadpool(request.app.state.resource_budget.check_disk)
                    if not generation:
                        await validate_mutation_body(request, settings)
                response = await call_next(request)
            except StarletteHTTPException as exc:
                if generation and exc.detail == GENERATION_BUSY and "text/html" in request.headers.get("accept", ""):
                    response = RedirectResponse(f"/analysis/{generation[1]}?export_busy=1", status_code=303)
                else:
                    response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                if exc.detail == GENERATION_BUSY:
                    response.headers["Retry-After"] = "5"

    finally:
        if admitted_mutation:
            request.app.state.resource_budget.mutation_slots.release()
        if admitted_body:
            request.app.state.resource_budget.body_slots.release()
        if admitted_generation:
            request.app.state.resource_budget.generation_slots.release()
        request_id_var.reset(token)
        ENDPOINT.reset(processing_token)
        BROWSER_ENDPOINT.reset(browser_token)
    location = response.headers.get("Location", "")
    root_path = request.scope.get("root_path", "")
    if root_path and location.startswith("/") and not location.startswith("//"):
        if location != root_path and not location.startswith(root_path + "/"):
            response.headers["Location"] = root_path + location
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self' 'nonce-" + request.state.csp_nonce + "'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-src 'self'; frame-ancestors 'none'; object-src 'none'"
        )
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # Only the authenticated, non-HTML PDF preview may be framed by this app.
    if (getattr(request.scope.get('route'), 'path', '') == '/custom-cvs/{identifier}/preview'
            and response.headers.get('content-type', '').startswith('application/pdf')):
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'self'"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = (
            "private, no-store, no-transform"
            if "no-transform" in response.headers.get("Cache-Control", "") else "no-store"
        )
    response.set_cookie(
        settings.csrf_cookie_name,
        request.session.get("csrf_token", request.state.csrf_token),
        path=settings.app_root_path or "/",
        secure=request.url.scheme == "https" or settings.base_url.startswith("https://"),
        httponly=True,
        samesite="strict",
    )
    return response


class ConfiguredSessionMiddleware(SessionMiddleware):
    """Use Starlette's maintained cookie mechanism with opaque server-side sessions."""
    def __init__(self, app, settings=None):
        settings = settings or get_settings()
        signing_key = hmac.new(settings.csrf_secret.encode(),
                               f"session-v2:{settings.base_url}:{settings.demo_mode}:{settings.app_root_path}".encode(),
                               hashlib.sha256).hexdigest()
        options = dict(secret_key=signing_key, session_cookie=settings.session_cookie_name, path=settings.app_root_path or "/",
                       max_age=settings.session_ttl_seconds, same_site="strict")
        super().__init__(app, https_only=settings.base_url.startswith("https://"), **options)
        self.https_sessions = SessionMiddleware(app, https_only=True, **options)
        self._read_only_cookie_names = (settings.session_cookie_name.encode() + b'=', settings.csrf_cookie_name.encode() + b'=')

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        root = scope.get('root_path', '')
        if root and path.startswith(root + '/'):
            path = path[len(root):]
        polling = scope.get('method') == 'GET' and (
            path == '/queue/status' or re.fullmatch(r'/tasks/[a-f0-9]{32}', path)
            or re.fullmatch(r'/api/v1/benchmarks/[a-f0-9]{32}', path)
        )
        original_send = send
        if polling:
            async def read_only_send(message):
                # A delayed poll from an old tab must not overwrite a freshly
                # switched account's session/CSRF cookies. Verification and
                # server-side revocation still run normally on every request.
                if message['type'] == 'http.response.start':
                    message['headers'] = [(name, value) for name, value in message.get('headers', [])
                                          if not (name.lower() == b'set-cookie' and value.startswith(self._read_only_cookie_names))]
                await original_send(message)
            send = read_only_send
        if scope.get("scheme") == "https":
            await self.https_sessions(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


def create_app(settings=None, shared_account=False):
    application = FastAPI(title="AI Resume Tailoring Automation Platform", version="0.1.0", lifespan=lifespan)
    application.state.shared_account = shared_account
    if settings is not None:
        application.state.settings_override = settings
    application.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
    application.middleware("http")(request_context)
    application.include_router(router)
    application.include_router(custom_cv_router)
    application.include_router(benchmark_router)
    application.include_router(batch_router)
    application.include_router(job_search_router)
    application.include_router(profile_import_router)
    if not shared_account:
        application.add_middleware(AccountRoutingMiddleware)
        application.add_middleware(ConfiguredSessionMiddleware, settings=settings)
        application.add_middleware(RequestSizeMiddleware)
        application.add_middleware(AuthBoundaryMiddleware)
    return application


app = create_app()
