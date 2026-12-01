"""全平台工程整改核心红线回归测试（RAG 真实性、RQ 默认分发与 Runner 安全隔离）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.automation.isolation import IsolationSpec, build_container_command
from app.modules.automation.runner import run_local_command
from app.modules.execution.rq_dispatcher import resolve_dispatch_mode
from app.modules.knowledge.embedding import EmbeddingServiceError, embed_texts
from app.workers.rq_worker import register_all_handlers


def test_formal_environment_forbids_fake_local_hash_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    """正式环境未配置 Embedding 模型时必须返回不可用，严禁静默使用 local_hash 伪向量。"""
    from app.modules.knowledge import embedding as emb_mod

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(emb_mod, "settings", SimpleNamespace(ENVIRONMENT="production"))
    monkeypatch.setattr(emb_mod, "resolve_embedding_model_config", lambda *args, **kwargs: None)
    res = embed_texts(None, organization_id=1, texts=["接口测试规范"])  # type: ignore[arg-type]
    assert res.vector_available is False
    assert res.vectors == []
    assert res.degraded_reason == "embedding_model_not_configured"

    fake_cfg = SimpleNamespace(
        id=1,
        provider="local_hash",
        model_id="fake-hash",
        base_url="",
        api_key_encrypted="",
        extra_json={},
    )
    monkeypatch.setattr(emb_mod, "resolve_embedding_model_config", lambda *args, **kwargs: fake_cfg)
    with pytest.raises(EmbeddingServiceError):
        embed_texts(None, organization_id=1, texts=["禁止哈希向量"])  # type: ignore[arg-type]


def test_formal_environment_defaults_to_rq_and_registers_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    """正式环境默认任务分发模式必须为 rq，且独立 Worker 能注册业务 Handler。"""
    from app.modules.execution import rq_dispatcher

    monkeypatch.delenv("EXECUTION_DISPATCH_MODE", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(rq_dispatcher, "settings", SimpleNamespace(ENVIRONMENT="production"))
    assert resolve_dispatch_mode() == "rq"

    registered = register_all_handlers()
    assert "pipeline" in registered


def test_container_isolation_enforces_least_privilege_and_offline_network(tmp_path: Path) -> None:
    """容器隔离命令必须强制低权限用户、只读根文件系统、禁用特权与离线 --network=none。"""
    workspace = tmp_path / "ws"
    step_tmp = tmp_path / "tmp"
    workspace.mkdir()
    step_tmp.mkdir()
    spec = IsolationSpec(
        isolation_mode="container",
        network_isolation_level="os_namespace_none",
        network_isolation_note="container --network=none",
        container_image="python:3.12-slim",
        container_name="atp-step-test",
        memory_mb=512,
        cpus="1.0",
        pids_limit=64,
    )
    cmd = build_container_command(
        spec=spec,
        workspace_root=workspace,
        working_subpath="",
        step_tmp_dir=step_tmp,
        env={"SAFE_VAR": "1"},
        inner_args=["echo", "hello"],
        network_policy="offline",
    )
    joined = " ".join(cmd)
    assert "--user 65534:65534" in joined
    assert "--read-only" in joined
    assert "--cap-drop=ALL" in joined
    assert "--security-opt=no-new-privileges" in joined
    assert "--network=none" in joined
    assert "--privileged" not in joined
    assert "docker.sock" not in joined


def test_subprocess_offline_mode_reports_honest_isolation_level(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """子进程离线模式必须如实标注 proxy_env_best_effort，不得宣称 OS 级网络隔离。"""
    monkeypatch.setenv("LOCAL_RUNNER_ISOLATION_MODE", "restricted_subprocess")
    res = run_local_command(
        command="echo ok",
        workspace_root=tmp_path,
        env={},
        secret_values=[],
        project_id=1,
        run_id=1,
        step_key="step_1",
        timeout_seconds=10,
        network_policy="offline",
    )
    assert res.exit_code == 0
    assert res.isolation_mode == "restricted_subprocess"
    assert res.network_isolation_level == "proxy_env_best_effort"
