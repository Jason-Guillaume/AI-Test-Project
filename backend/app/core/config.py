"""平台统一配置管理（参考 fastapi/full-stack-fastapi-template f8c6c147，MIT）。

所有敏感配置由环境变量注入；生产环境强制拦截弱密钥与默认占位符。
"""
from __future__ import annotations

import base64
import hashlib
import re
from functools import lru_cache
from typing import Literal
from urllib.parse import unquote, urlsplit

from cryptography.fernet import Fernet
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

_KNOWN_DEV_SECRET_KEYS: frozenset[str] = frozenset({
    "dev-only-insecure-secret-key-change-me-32chars",
    "v2-compose-dev-secret-key-at-least-32-chars",
    "test-v2-secret-key-at-least-32-characters-long",
})
_SECRET_KEY_FORBIDDEN_MARKERS: tuple[str, ...] = (
    "change-me",
    "dev-secret-key",
    "test-v2-secret",
    "at-least-32",
)
_ENCRYPTION_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _derive_fernet_from_secret(secret: str) -> str:
    """按非生产回退逻辑由 SECRET_KEY 派生 Fernet 密钥，用于生产环境反向拦截。"""
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


_KNOWN_DEV_DERIVED_FERNET_KEYS: frozenset[str] = frozenset(
    _derive_fernet_from_secret(item) for item in _KNOWN_DEV_SECRET_KEYS
)


def _validate_secret_key(key: str) -> None:
    if (
        key in _KNOWN_DEV_SECRET_KEYS
        or len(key) < 32
        or len(set(key)) < 12
        or any(marker in key.lower() for marker in _SECRET_KEY_FORBIDDEN_MARKERS)
    ):
        raise ValueError("生产环境必须配置不少于 32 位的独立高强度签名密钥")


def _validate_encryption_keys(primary_key: str, previous_keys: str, key_id: str, secret_key: str) -> None:
    normalized_key_id = key_id.strip()
    if not _ENCRYPTION_KEY_ID_PATTERN.fullmatch(normalized_key_id):
        raise ValueError("生产环境 ENCRYPTION_KEY_ID 不能为空且仅允许字母、数字、点、下划线和短横线")
    keys = [primary_key.strip(), *(v.strip() for v in previous_keys.split(",") if v.strip())]
    if len(keys) != len(set(keys)):
        raise ValueError("生产环境主加密密钥与历史轮换密钥不可重复")
    secret_derived = _derive_fernet_from_secret(secret_key)
    for candidate in keys:
        if (
            len(candidate) != 44
            or len(set(candidate)) < 12
            or candidate == secret_key
            or candidate == secret_derived
            or candidate in _KNOWN_DEV_DERIVED_FERNET_KEYS
        ):
            raise ValueError("生产环境必须提供独立有效的 Fernet 密钥")
        try:
            Fernet(candidate.encode("ascii"))
        except (UnicodeEncodeError, ValueError):
            raise ValueError("生产环境 Fernet 密钥格式无效") from None


def _validate_endpoint(url: str, *, origin: bool = False) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or "*" in parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or (origin and parsed.path) or any(c.isspace() for c in url)):
        raise ValueError("生产公开地址和跨域来源必须使用明确的 HTTPS 地址")
    if parsed.port == 0:
        raise ValueError("公开地址端口无效")


def _validate_connections(database_url: str, redis_url: str) -> None:
    try:
        database = make_url(database_url)
        redis = urlsplit(redis_url)
        if database.get_backend_name() != "postgresql" or not database.username or not database.host or not database.database:
            raise ValueError
        if redis.scheme not in {"redis", "rediss"} or not redis.hostname:
            raise ValueError
        passwords = (database.password or "", unquote(redis.password or ""))
    except (ArgumentError, ValueError):
        raise ValueError("生产数据库或 Redis 连接配置无效") from None
    if any(len(p) < 16 or len(set(p)) < 8 or "atp_v2_dev_pass" in p for p in passwords):
        raise ValueError("生产数据库和 Redis 必须提供独立强密码")
    if passwords[0] == passwords[1]:
        raise ValueError("数据库与 Redis 不可复用密码")


class Settings(BaseSettings):
    """V2 后端全局配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    APP_NAME: str = "AI-Test-Project V2"
    APP_VERSION: str = "2.1.0"
    ENVIRONMENT: Literal["development", "test", "production"] = "development"  # development | test | production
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
        if self.ENVIRONMENT != "production":
            return self
        key = self.SECRET_KEY.strip()
        _validate_secret_key(key)
        _validate_encryption_keys(self.ENCRYPTION_KEY, self.ENCRYPTION_PREVIOUS_KEYS, self.ENCRYPTION_KEY_ID, key)
        _validate_connections(self.DATABASE_URL, self.REDIS_URL)
        if not self.cors_origin_list:
            raise ValueError("生产环境必须显式指定跨域来源")
        for origin in self.cors_origin_list:
            _validate_endpoint(origin, origin=True)
        _validate_endpoint(self.PUBLIC_APP_BASE_URL)
        if self.PUBLIC_REPORT_BASE_URL:
            _validate_endpoint(self.PUBLIC_REPORT_BASE_URL)
        return self


@lru_cache
def get_settings() -> Settings:
    """获取缓存的全局配置单例。"""
    return Settings()


settings = get_settings()
