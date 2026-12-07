"""平台统一配置管理（参考 fastapi/full-stack-fastapi-template f8c6c147，MIT）。

所有敏感配置由环境变量注入；生产环境强制拦截弱密钥与默认占位符。
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """V2 后端全局配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "AI-Test-Project V2"
    APP_VERSION: str = "2.1.0"
    ENVIRONMENT: str = "development"  # development | test | production
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = "postgresql+psycopg://root:root@127.0.0.1:5432/testplatform_v2"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_RECYCLE: int = 1800

    REDIS_URL: str = "redis://127.0.0.1:6379/1"

    SECRET_KEY: str = "dev-only-insecure-secret-key-change-me-32chars"
    ENCRYPTION_KEY: str = ""  # 留空时在非生产环境由 SECRET_KEY 派生；生产环境必须显式配置
    ENCRYPTION_KEY_ID: str = "primary"  # 当前主加密密钥逻辑标识（用于密文轮换追踪）
    ENCRYPTION_PREVIOUS_KEYS: str = ""  # 逗号分隔的历史 Fernet 密钥，仅用于平滑解密轮换前密文
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 小时

    MAX_LOGIN_ATTEMPTS: int = 5
    LOCKOUT_MINUTES: int = 15

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5180,http://127.0.0.1:5180"
    OUTBOUND_ALLOWED_HOSTS: str = ""
    PUBLIC_APP_BASE_URL: str = ""
    PUBLIC_REPORT_BASE_URL: str = ""
    ALLURE_CLI_PATH: str = ""
    ALLOWED_GIT_HOSTS: str = "codeup.aliyun.com,github.com,gitlab.com"
    PIPELINE_GIT_CACHE_ROOT: str = ""
    PIPELINE_VENV_CACHE_ROOT: str = ""
    DEFAULT_SCHEDULE_TIMEZONE: str = "Asia/Shanghai"
    DEFAULT_REPORT_SHARE_TTL_HOURS: int = 168
    ALLURE_RETENTION_DAYS: int = 30
    ALLURE_KEEP_LATEST_VERSIONS: int = 20
    ALLURE_REPORT_ROOT: str = ""
    ALLURE_STATIC_OFFLOAD_ENABLED: bool = False
    ALLURE_INTERNAL_REDIRECT_PREFIX: str = "/_internal_allure"
    ALLURE_AUTH_CACHE_ENABLED: bool = False
    ALLURE_AUTH_CACHE_TTL_SECONDS: int = 45
    ALLURE_PRECOMPRESS_GZIP_SIDECARS: bool = True
    SCRIPT_ISOLATION_BACKEND: str = ""
    SCRIPT_OCI_RUNTIME: str = "docker"
    SCRIPT_OCI_ALLOWED_IMAGES: str = ""
    SCRIPT_OCI_DEFAULT_IMAGE: str = ""
    SCRIPT_OCI_MEMORY_LIMIT: str = "512m"
    SCRIPT_OCI_CPU_LIMIT: str = "1.0"
    SCRIPT_OCI_PIDS_LIMIT: int = 128
    SCRIPT_OCI_TMPFS_SIZE_MB: int = 64
    SCRIPT_OCI_SECCOMP_PROFILE: str = ""
    SUPERAGENT_PROVIDER_INFLIGHT_LIMIT: int = 0
    SUPERAGENT_PROJECT_INFLIGHT_LIMIT: int = 0
    SUPERAGENT_ORG_INFLIGHT_LIMIT: int = 0
    SUPERAGENT_MODEL_INFLIGHT_LIMIT: int = 0
    SUPERAGENT_ORG_DAILY_COST_USD: float = 0.0
    SUPERAGENT_PROJECT_DAILY_COST_USD: float = 0.0

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]

    @property
    def outbound_allowed_host_list(self) -> list[str]:
        return [item.strip().lower() for item in self.OUTBOUND_ALLOWED_HOSTS.split(",") if item.strip()]

    @property
    def allowed_git_host_list(self) -> list[str]:
        return [item.strip().lower() for item in self.ALLOWED_GIT_HOSTS.split(",") if item.strip()]

    @property
    def effective_report_base_url(self) -> str:
        """返回用于对外公开 Allure 报告链接的基准 URL（优先独立报告域，其次平台外部域名）。"""
        return (self.PUBLIC_REPORT_BASE_URL or self.PUBLIC_APP_BASE_URL or "").strip().rstrip("/")

    @model_validator(mode="after")
    def _validate_production_security(self) -> Settings:
        """生产环境禁止默认密钥与过短密钥。"""
        if self.ENVIRONMENT == "production":
            if "change-me" in self.SECRET_KEY or len(self.SECRET_KEY) < 32:
                raise ValueError("生产环境必须配置不少于 32 位的高强度 SECRET_KEY")
            if not self.ENCRYPTION_KEY:
                raise ValueError("生产环境必须显式配置 ENCRYPTION_KEY（Fernet 密钥）")
        return self


@lru_cache
def get_settings() -> Settings:
    """获取缓存的全局配置单例。"""
    return Settings()


settings = get_settings()
