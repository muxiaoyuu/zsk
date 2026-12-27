# Loads and validates runtime settings shared by the API, Alembic, and worker.

from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

BACKEND_ROOT = Path(__file__).resolve().parents[1]
Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]


class PromptItem(BaseModel):
    type: Literal["faq", "recommended", "shortcut"]
    label: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=500)
    rank: int = Field(default=0, ge=0)
    enabled: bool = True


def default_prompt_items() -> list[PromptItem]:
    """Provide neutral editable prompts that make no claims about the knowledge base."""
    return [
        PromptItem(type="faq", label="适用范围", prompt="知识库中这项规定适用于哪些情况？"),
        PromptItem(type="recommended", label="办理流程", prompt="请根据知识库说明这项业务的办理流程。"),
        PromptItem(type="shortcut", label="核对所需材料", prompt="办理这项业务要准备哪些材料？"),
    ]


class Settings(BaseSettings):
    """Keep filesystem, model, retrieval, and resource limits outside application code."""

    model_config = SettingsConfigDict(env_prefix="KB_", env_file=BACKEND_ROOT / ".env", extra="ignore")

    database_path: Path
    checkpoint_path: Path
    originals_dir: Path
    swagger_dir: Path
    frontend_dir: Path = BACKEND_ROOT.parent / "frontend" / "dist"
    tenant_id: Identifier
    kb_id: Identifier
    default_library_name: str = Field(default="默认知识库", min_length=1, max_length=120)
    config_rev: int = Field(ge=1)
    index_generation: int = Field(ge=1)
    es_url: HttpUrl
    es_index: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,127}$")
    milvus_url: HttpUrl
    milvus_collection: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,127}$")
    ollama_url: HttpUrl
    embed_url: HttpUrl
    rerank_url: HttpUrl
    chat_model: str = Field(min_length=1)
    embed_model: str = Field(min_length=1)
    rerank_model: str = Field(min_length=1)
    model_connection_allowlist: list[HttpUrl] = Field(default_factory=list)
    model_fernet_keys: dict[str, SecretStr] = Field(default_factory=dict)
    model_fernet_active_version: str = "v1"
    model_probe_timeout: float = Field(default=20, gt=0, le=120)
    chat_context: int = Field(default=4096, ge=1024, le=4096)
    chat_output: int = Field(default=512, ge=64, le=512)
    chat_temperature: float = Field(default=0.2, ge=0, le=2)
    chat_keep_alive: str = "10m"
    embed_keep_alive: str = "0"
    chat_queue_size: int = Field(default=3, ge=0, le=16)
    chat_queue_seconds: float = Field(default=30, gt=0)
    auth_ttl_seconds: int = Field(default=3600, ge=60)
    login_attempts_per_minute: int = Field(default=8, ge=1)
    upload_limit_bytes: int = Field(default=1_048_576, ge=1024)
    binary_upload_limit_bytes: int = Field(default=16_777_216, ge=1024)
    docx_max_expanded_bytes: int = Field(default=67_108_864, ge=1024)
    pdf_max_pages: int = Field(default=200, ge=1)
    pdf_ocr_dpi: int = Field(default=180, ge=72, le=600)
    pdf_ocr_max_pixels: int = Field(default=6_000_000, ge=16_384, le=32_000_000)
    pdf_ocr_min_chars: int = Field(default=24, ge=1)
    pdf_ocr_threads: int = Field(default=2, ge=1, le=16)
    image_max_pixels: int = Field(default=12_000_000, ge=16384, le=32000000)
    xlsx_max_rows: int = Field(default=10000, ge=1, le=100000)
    xlsx_max_columns: int = Field(default=128, ge=1, le=512)
    chunk_size_tokens: int = Field(default=500, ge=64, le=2048)
    chunk_overlap_tokens: int = Field(default=60, ge=0)
    max_chunks: int = Field(default=512, ge=1)
    chunk_preview_limit_bytes: int = Field(default=12_288, ge=1024, le=262_144)
    embed_batch: int = Field(default=8, ge=1, le=32)
    embed_dimensions: Literal[1024] = 1024
    embed_timeout: float = Field(default=30, gt=0)
    search_mode: Literal["hybrid", "keyword", "vector"] = "hybrid"
    recall_top_k: int = Field(default=30, ge=1, le=100)
    bm25_min_score: float = Field(default=0, ge=0)
    dense_min_score: float = Field(default=0.4, ge=-1, le=1)
    rrf_k: int = Field(default=60, ge=1)
    bm25_weight: float = Field(default=0.5, gt=0)
    dense_weight: float = Field(default=0.5, gt=0)
    rerank_enabled: bool = True
    allow_rerank_fallback: bool = False
    rerank_top_n: int = Field(default=20, ge=1, le=100)
    rerank_batch: int = Field(default=4, ge=1, le=8)
    rerank_pair_bytes: int = Field(default=1400, ge=512)
    rerank_min_score: float = 0
    evidence_limit: int = Field(default=6, ge=1, le=12)
    evidence_budget_bytes: int = Field(default=2400, ge=256)
    query_timeout: float = Field(default=5, gt=0)
    model_timeout: float = Field(default=90, gt=0)
    worker_poll_seconds: float = Field(default=1, gt=0)
    job_lease_seconds: int = Field(default=300, ge=30)
    job_retry_seconds: int = Field(default=20, ge=1)
    heartbeat_seconds: float = Field(default=15, gt=0)
    run_reconnect_grace_seconds: float = Field(default=60, gt=0)
    run_event_retention_seconds: int = Field(default=86_400, ge=1)
    prompt_items: list[PromptItem] = Field(default_factory=default_prompt_items, max_length=60)
    export_browser_path: Path | None = None
    export_pdf_timeout: float = Field(default=30, gt=0, le=120)
    export_ttl_seconds: int = Field(default=900, ge=1)
    export_max_turns: int = Field(default=500, ge=1, le=2000)
    eval_max_cases: int = Field(default=200, ge=1, le=500)
    eval_max_queued: int = Field(default=3, ge=0, le=20)
    graphrag_enabled: bool = False
    eval_case_timeout: float = Field(default=120, gt=0, le=600)

    @field_validator("es_url", "milvus_url", "ollama_url", "embed_url", "rerank_url")
    @classmethod
    def loopback_only(cls, url: HttpUrl) -> HttpUrl:
        """Require literal loopback endpoints without credentials or redirect targets."""
        host = (url.host or "").strip("[]")
        if not ip_address(host).is_loopback or url.username or url.password or url.query or url.fragment:
            raise ValueError("expected a credential-free loopback service URL")
        if url.path not in (None, "", "/"):
            raise ValueError("expected a service base URL without a path")
        return url

    @field_validator("database_path", "checkpoint_path", "originals_dir", "swagger_dir", "frontend_dir")
    @classmethod
    def resolve_paths(cls, value: Path) -> Path:
        """Resolve local paths consistently for all backend entry points."""
        return (BACKEND_ROOT / value).resolve()

    @model_validator(mode="after")
    def check_limits(self) -> "Settings":
        """Reject ambiguous persistence paths and inconsistent processing limits."""
        if self.database_path == self.checkpoint_path:
            raise ValueError("business database and graph checkpoint database must be separate")
        if self.embed_url == self.ollama_url:
            raise ValueError("use a separate CPU-only Ollama endpoint for embeddings")
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("chunk overlap must be smaller than chunk size")
        if self.evidence_limit > self.rerank_top_n:
            raise ValueError("evidence limit must not exceed rerank_top_n")
        if self.job_lease_seconds <= max(self.query_timeout * 3, self.embed_timeout):
            raise ValueError("job lease must cover an indexing batch")
        return self

    def database_url(self, asynchronous: bool = False) -> URL:
        """Build a SQLite URL without interpreting special characters in paths."""
        driver = "sqlite+aiosqlite" if asynchronous else "sqlite"
        return URL.create(driver, database=str(self.database_path))


@lru_cache
def get_settings() -> Settings:
    """Load and cache settings once per process."""
    return Settings()
