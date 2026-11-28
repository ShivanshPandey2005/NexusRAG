import os
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()

class Settings(BaseSettings):
    # API Configurations
    # Paid OpenAI use (embeddings AND chat) is OFF unless ALLOW_PAID_OPENAI=1, even if a key is present.
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "") if os.getenv("ALLOW_PAID_OPENAI", "") == "1" else ""
    COHERE_API_KEY: str = os.getenv("COHERE_API_KEY", "")
    
    # LLM answer generation (uses OPENAI_API_KEY; extractive fallback if unset)
    LLM_MODEL: str = os.getenv("LLM_MODEL", "gpt-4o-mini")
    # Spend guards: max LLM calls per user and in total per UTC day (then excerpts are returned)
    LLM_DAILY_LIMIT_PER_USER: int = int(os.getenv("LLM_DAILY_LIMIT_PER_USER", "30"))
    LLM_DAILY_LIMIT_GLOBAL: int = int(os.getenv("LLM_DAILY_LIMIT_GLOBAL", "300"))
    LLM_MAX_TOKENS: int = int(os.getenv("LLM_MAX_TOKENS", "600"))

    # Auth / API hardening
    AUTH_SECRET: str = os.getenv("AUTH_SECRET", "")
    CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "*")
    MAX_UPLOAD_BYTES: int = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))

    # Optional: this account can also read pre-auth (unscoped) knowledge bases,
    # so documents uploaded before per-user scoping stay reachable (no data moved/deleted).
    LEGACY_OWNER_EMAIL: str = os.getenv("LEGACY_OWNER_EMAIL", "").strip().lower()

    TRUSTED_IP_HEADER: str = os.getenv("TRUSTED_IP_HEADER", "")  # off until verified on the host

    # Qdrant Configurations
    QDRANT_HOST: str = os.getenv("QDRANT_HOST", "localhost")
    QDRANT_PORT: int = int(os.getenv("QDRANT_PORT", "6333"))
    QDRANT_API_KEY: str = os.getenv("QDRANT_API_KEY", "")
    QDRANT_URL: str = os.getenv("QDRANT_URL", "")
    
    # Model Configurations
    DENSE_EMBEDDING_MODEL: str = "text-embedding-3-small"
    DENSE_EMBEDDING_DIM: int = 1536
    SPARSE_EMBEDDING_MODEL: str = "bm25"
    
    # Default Chunker Settings
    DEFAULT_CHUNK_SIZE: int = 400
    DEFAULT_CHUNK_OVERLAP: int = 80
    
    # Reranker Settings
    RERANKER_MODEL: str = "rerank-english-v3.0"
    RERANK_RELEVANCE_THRESHOLD: float = 0.45
    RERANK_TOP_K: int = 5

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()
if os.getenv("ALLOW_PAID_OPENAI", "") != "1":
    settings.OPENAI_API_KEY = ""  # paid OpenAI calls (embeddings + chat) stay off by default
