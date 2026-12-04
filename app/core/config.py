from functools import lru_cache
from pathlib import Path

from pydantic import Field, PrivateAttr, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_root_path: str = ""
    demo_mode: bool = False
    private_base_url: str = ""
    demo_data_dir: Path | None = None
    demo_csrf_secret_file: Path | None = None
    _shared_account: bool = PrivateAttr(default=False)
    session_ttl_seconds: int = Field(default=28800, ge=1)
    app_username: str | None = None
    app_password: str | None = None
    csrf_secret: str = "change-this-csrf-secret"
    base_url: str = "http://localhost:8000"
    app_build_sha: str = "development"
    app_build_timestamp: str = "unknown"
    data_dir: Path = Path("data")
    n8n_webhook_url: str = ""
    n8n_webhook_secret: str = ""
    ai_provider: str = Field(default="ollama", pattern="^(mock|n8n|ollama|gemini|auto)$")
    llm_provider: str = Field(default="", pattern="^(|mock|n8n|ollama|gemini|auto)$")
    llm_fallback_provider: str = Field(default="gemini", pattern="^(|mock|ollama|gemini|none)$")
    profile_mode: str = Field(default="production", pattern="^(production|sample)$")
    profile_onboarding_enabled: bool = True
    request_timeout_seconds: float = 60.0
    ollama_base_url: str = "http://127.0.0.1:11434"
    hybrid_retrieval_enabled: bool = False
    analysis_graph_enabled: bool = False
    embedding_model: str = ""
    embedding_model_revision: str = "1"
    embedding_base_url: str = "http://127.0.0.1:11434"
    embedding_timeout_seconds: float = Field(default=10.0, ge=0.1, le=60)
    ollama_model: str = "gemma4:12b-it-q4_K_M"
    ollama_connect_timeout_seconds: float = 10.0
    ollama_read_timeout_seconds: float = 540.0
    ollama_timeout_seconds: float = 540.0
    ollama_keep_alive: str = "15m"
    ollama_max_concurrency: int = 1
    ollama_num_predict: int = 8192
    ollama_num_ctx: int = 32768
    ollama_tokenizer_path: str | None = None
    ollama_analysis_output_tokens: int = Field(default=6144, ge=512, le=32768)
    ollama_resume_output_tokens: int = Field(default=6144, ge=512, le=32768)
    ollama_analysis_recovery_calls: int = Field(default=4, ge=0, le=8)
    ollama_draft_review_enabled: bool = True
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_connect_timeout_seconds: float = 15.0
    gemini_read_timeout_seconds: float = 60.0
    gemini_timeout_seconds: float = 60.0
    gemini_max_retries: int = 0
    llm_operation_budget_seconds: float = 720.0
    processing_required: bool = False
    processing_url: str = ""
    processing_token: str = ""
    demo_processing_url: str = ""
    demo_processing_token: str = ""
    browser_processing_url: str = ""
    browser_processing_token: str = ""
    demo_browser_processing_url: str = ""
    demo_browser_processing_token: str = ""
    auto_delete_history: bool = False
    max_pending_tasks: int = Field(default=4, ge=1, le=20)
    ai_daily_call_limit: int = Field(default=300, ge=0, le=10000)
    demo_ai_daily_call_limit: int = Field(default=60, ge=1, le=10000)
    storage_quota_bytes: int = Field(default=536870912, ge=33554432)
    demo_storage_quota_bytes: int = Field(default=134217728, ge=33554432)
    reference_cv_max_bytes: int = 10_000_000
    profile_photo_max_bytes: int = 10_000_000
    max_job_description_chars: int = 30_000
    rate_limit_per_minute: int = 20
    job_fetch_timeout_seconds: float = 12.0
    job_fetch_max_bytes: int = 2_000_000
    job_fetch_max_redirects: int = 3
    job_fetch_playwright_enabled: bool = True
    bezrobocie_mcp_enabled: bool = False
    bezrobocie_mcp_url: str = "https://bezrobocie.co/api/mcp/public"
    bezrobocie_mcp_token: SecretStr = SecretStr("")
    eldorado_mcp_enabled: bool = False

    @property
    def csrf_cookie_name(self) -> str:
        return "demo_csrf_token" if self.demo_mode and not self._shared_account else "csrf_token"

    @property
    def session_cookie_name(self) -> str:
        return "demo_session" if self.demo_mode and not self._shared_account else "session"

    @property
    def active_llm_provider(self) -> str:
        return self.llm_provider or self.ai_provider or "ollama"

    @property
    def master_profile_path(self) -> Path:
        return self.data_dir / "master_profile.json"

    @property
    def skills_path(self) -> Path:
        return self.data_dir / "skills.json"

    @property
    def auth_file_path(self) -> Path:
        return self.data_dir / "auth.json"

    @property
    def reference_cvs_path(self) -> Path:
        return self.data_dir / "reference_cvs"

    @property
    def profile_photo_path(self) -> Path:
        return self.data_dir / "profile_photo"

    @property
    def tasks_path(self) -> Path:
        return self.data_dir / "tasks"


@lru_cache
def get_settings() -> Settings:
    return Settings()
