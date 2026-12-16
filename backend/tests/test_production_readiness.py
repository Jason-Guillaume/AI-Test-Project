"""生产配置 fail-closed 矩阵与就绪探针回归测试。"""
from __future__ import annotations

import base64
import hashlib
import secrets
import socket

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pytest import MonkeyPatch

from app.core.config import Settings, settings


def _derive_fernet(secret: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest()).decode("ascii")


def _valid_production_env() -> dict[str, str]:
    pg_pass = secrets.token_hex(24)
    redis_pass = secrets.token_hex(24)
    return {
        "ENVIRONMENT": "production",
        "SECRET_KEY": secrets.token_urlsafe(48),
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "ENCRYPTION_KEY_ID": "prod-k1",
        "ENCRYPTION_PREVIOUS_KEYS": Fernet.generate_key().decode(),
        "DATABASE_URL": f"postgresql+psycopg://atp_v2:{pg_pass}@postgres:5432/testplatform_v2",
        "REDIS_URL": f"redis://:{redis_pass}@redis:6379/0",
        "PUBLIC_APP_BASE_URL": "https://app.example.test",
        "PUBLIC_REPORT_BASE_URL": "https://reports.example.test",
        "CORS_ORIGINS": "https://app.example.test",
    }


def test_production_settings_accepts_strong_independent_config() -> None:
    """独立高强度凭据与明确 HTTPS 来源的生产配置应当通过校验。"""
    cfg = Settings(_env_file=None, **_valid_production_env())
    assert cfg.ENVIRONMENT == "production"
    assert cfg.ENCRYPTION_KEY_ID == "prod-k1"
    assert cfg.cors_origin_list == ["https://app.example.test"]


@pytest.mark.parametrize(
    ("field", "override"),
    [
        ("SECRET_KEY", "dev-only-insecure-secret-key-change-me-32chars"),
        ("SECRET_KEY", "v2-compose-dev-secret-key-at-least-32-chars"),
        ("SECRET_KEY", "test-v2-secret-key-at-least-32-characters-long"),
        ("SECRET_KEY", "short-key"),
        ("ENCRYPTION_KEY", ""),
        ("ENCRYPTION_KEY", _derive_fernet("dev-only-insecure-secret-key-change-me-32chars")),
        ("ENCRYPTION_KEY", _derive_fernet("v2-compose-dev-secret-key-at-least-32-chars")),
        ("ENCRYPTION_KEY_ID", ""),
        ("ENCRYPTION_KEY_ID", "   "),
        ("ENCRYPTION_KEY_ID", "invalid key/id"),
        ("ENCRYPTION_PREVIOUS_KEYS", "not-a-fernet-key"),
        ("ENCRYPTION_PREVIOUS_KEYS", "非ASCII非法密钥"),
        ("DATABASE_URL", "postgresql+psycopg://atp_v2:atp_v2_dev_pass@postgres:5432/testplatform_v2"),
        ("REDIS_URL", "redis://redis:6379/0"),
        ("REDIS_URL", "redis://:short@redis:6379/0"),
        ("PUBLIC_APP_BASE_URL", ""),
        ("PUBLIC_APP_BASE_URL", "http://app.example.test"),
        ("PUBLIC_REPORT_BASE_URL", "http://reports.example.test"),
        ("CORS_ORIGINS", "*"),
        ("CORS_ORIGINS", "https://app.example.test/subpath"),
        ("ENVIRONMENT", "prod"),
    ],
)
def test_production_settings_rejects_insecure_config_without_leaking_secrets(field: str, override: str) -> None:
    """生产模式下任一非法或回退配置均须 fail-closed，且报错不泄露凭据原文。"""
    env = _valid_production_env()
    redis_pass = env["REDIS_URL"].split("://:")[1].split("@")[0]
    env[field] = override
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, **env)
    message = str(exc_info.value)
    assert redis_pass not in message
    assert env["SECRET_KEY"] not in message


def test_production_settings_rejects_duplicate_and_derived_encryption_keys() -> None:
    """主/历史加密密钥重复、与 SECRET_KEY 派生相同、以及 PG/Redis 密码复用均须被拦截。"""
    base = _valid_production_env()
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**base, "ENCRYPTION_PREVIOUS_KEYS": base["ENCRYPTION_KEY"]})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**base, "ENCRYPTION_KEY": _derive_fernet(base["SECRET_KEY"])})
    reused = secrets.token_hex(24)
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            **{
                **base,
                "DATABASE_URL": f"postgresql+psycopg://atp_v2:{reused}@postgres:5432/testplatform_v2",
                "REDIS_URL": f"redis://:{reused}@redis:6379/0",
            },
        )


def test_redis_disconnect_prevents_readiness(client: TestClient, monkeypatch: MonkeyPatch) -> None:
    """保留一个未监听的回环端口，验证真实连接拒绝及错误脱敏。"""
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        port = endpoint.getsockname()[1]
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        monkeypatch.setattr(settings, "REDIS_URL", f"redis://:fixture-credential@127.0.0.1:{port}/0")
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["code"] == "QUEUE_UNAVAILABLE"
    assert "fixture-credential" not in response.text
    assert client.get("/healthz").status_code == 200


def test_readyz_returns_ready_when_db_and_redis_healthy(client: TestClient, monkeypatch: MonkeyPatch) -> None:
    """生产模式下 DB 与 Redis 均正常时 /readyz 应返回 200 ready。"""

    class _HealthyRedis:
        def __enter__(self) -> _HealthyRedis:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def ping(self) -> bool:
            return True

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: _HealthyRedis())
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_production_compose_redis_config_avoids_sticky_tmp_and_is_restart_safe() -> None:
    """D02 契约：生产 Compose 的 Redis 配置必须避开 sticky /tmp 并在重启时幂等重建受控权限文件。"""
    from pathlib import Path

    compose_text = (Path(__file__).resolve().parents[2] / "deploy" / "compose.production.yml").read_text(encoding="utf-8")
    assert "/tmp/redis.conf" not in compose_text
    assert "/run/redis" in compose_text
    assert "chmod 0750" in compose_text
    assert "chmod 0600" in compose_text
    assert "rm -f" in compose_text
    assert "appendonly yes" in compose_text
    assert "docker-entrypoint.sh redis-server" in compose_text
