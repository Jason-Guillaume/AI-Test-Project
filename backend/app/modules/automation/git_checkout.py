"""受控 Git / Codeup 远端拉取、修订版本解析与独立工作区检出服务（CI-1）。

安全与正确性红线：
1. 凭据严禁写入 URL、YAML、命令参数、stdout 或产物；HTTPS 凭据仅通过一次性 GIT_ASKPASS 脚本传递，SSH 密钥通过 0600 临时文件传递并在 finally 清理；
2. 强制校验远端主机白名单（ALLOWED_GIT_HOSTS 或项目 AuthorizedTarget）、TLS 证书校验与 SSH 主机密钥校验；
3. 每次运行先拉取到受控缓存，再解析不可变 Commit SHA 并检出至独立 per-run 目录，绝不修改开发者工作区，失败显式报错绝不回退旧代码。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import settings
from app.core.errors import AppError
from app.modules.automation.runner import mask_sensitive_text
from app.modules.automation.workspace import validate_authorized_path

_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


@dataclass(slots=True)
class GitAuthBundle:
    """解密后的临时 Git 认证信息（仅在内存与受控临时文件生命周期内存在）。"""

    kind: str = "none"  # none / https_token / https_basic / ssh_key
    username: str = ""
    secret: str = ""
    ssh_known_hosts: str = ""

    def secret_values(self) -> list[str]:
        return [v for v in (self.secret,) if v]


@dataclass(slots=True)
class CheckoutResult:
    """检出结果：记录独立运行目录、实际检出分支与不可变 Commit SHA。"""

    run_dir: Path
    branch: str
    resolved_commit_sha: str
    source_kind: str  # remote_git / local_git / local_copy


def parse_credential_payload(kind: str, raw_secret: str) -> GitAuthBundle:
    """将 Credential 加密明文解析为 GitAuthBundle（支持纯 Token、JSON 用户名密码或 SSH 私钥）。"""
    cleaned = raw_secret.strip()
    if not cleaned:
        return GitAuthBundle()
    if cleaned.startswith("-----BEGIN "):
        return GitAuthBundle(kind="ssh_key", secret=cleaned)
    if cleaned.startswith("{"):
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict):
                if obj.get("private_key"):
                    return GitAuthBundle(
                        kind="ssh_key",
                        secret=str(obj["private_key"]),
                        ssh_known_hosts=str(obj.get("known_hosts") or ""),
                    )
                if obj.get("username") and (obj.get("password") or obj.get("token")):
                    return GitAuthBundle(
                        kind="https_basic",
                        username=str(obj["username"]),
                        secret=str(obj.get("password") or obj.get("token")),
                    )
                if obj.get("token"):
                    return GitAuthBundle(kind="https_token", username="oauth2", secret=str(obj["token"]))
        except json.JSONDecodeError:
            pass
    if kind in {"ssh_key", "git_ssh_key"}:
        return GitAuthBundle(kind="ssh_key", secret=cleaned)
    return GitAuthBundle(kind="https_token", username="oauth2", secret=cleaned)


def validate_branch_or_sha(value: str, *, allow_empty: bool = False, label: str = "分支名") -> str:
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise AppError(400, "INVALID_GIT_REF", f"{label}不能为空")
    if cleaned.startswith("-") or ".." in cleaned or not _SAFE_REF_RE.match(cleaned):
        raise AppError(400, "INVALID_GIT_REF", f"非法{label}：{value}")
    return cleaned


def validate_git_source_url(
    repo_url: str,
    *,
    authorized_hosts: set[str] | None = None,
    allow_local_fixture: bool = False,
) -> tuple[str, str]:
    """校验 Git 仓库地址合法性、禁止内嵌凭据并校验主机白名单。返回 (scheme, host)。"""
    raw = repo_url.strip()
    if not raw or "\x00" in raw or "\n" in raw:
        raise AppError(400, "INVALID_REPO_URL", "Git 仓库地址无效")

    # 本地受控 Git 夹具（仅非生产环境且路径必须在授权工作区内）
    if raw.startswith("file://") or raw.startswith("/"):
        if not allow_local_fixture or settings.ENVIRONMENT == "production":
            raise AppError(403, "LOCAL_GIT_REMOTE_FORBIDDEN", "生产环境禁止使用本地 file:// 仓库地址")
        local_path = raw[7:] if raw.startswith("file://") else raw
        validate_authorized_path(local_path, must_exist=True)
        return "file", "local"

    # SCP 风格 SSH: git@codeup.aliyun.com:org/repo.git
    scp_match = re.match(r"^[A-Za-z0-9._\-]+@([A-Za-z0-9.\-]+):(.+)$", raw)
    if scp_match:
        host = scp_match.group(1).lower()
        _enforce_allowed_git_host(host, authorized_hosts)
        return "ssh", host

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"https", "ssh", "http"} or not host:
        raise AppError(400, "INVALID_REPO_URL", f"不支持的 Git 仓库协议或地址：{repo_url}")
    if parsed.username or parsed.password:
        if scheme in {"http", "https"}:
            raise AppError(400, "EMBEDDED_CREDENTIALS_FORBIDDEN", "禁止在仓库 URL 中内嵌用户名、密码或 Token")
    if scheme == "http" and settings.ENVIRONMENT == "production":
        raise AppError(400, "INSECURE_GIT_PROTOCOL", "生产环境禁止使用明文 HTTP Git 协议，请改用 HTTPS 或 SSH")
    _enforce_allowed_git_host(host, authorized_hosts)
    return scheme, host


def _enforce_allowed_git_host(host: str, authorized_hosts: set[str] | None) -> None:
    allowed = set(settings.allowed_git_host_list)
    if authorized_hosts:
        allowed.update(h.lower() for h in authorized_hosts if h)
    if allowed and host not in allowed:
        raise AppError(403, "GIT_HOST_NOT_ALLOWED", f"Git 远端主机 {host} 不在平台允许白名单内")


def _get_git_cache_dir(project_id: int, repo_key: str) -> Path:
    base = Path(
        settings.PIPELINE_GIT_CACHE_ROOT
        or str(Path(tempfile.gettempdir()) / "atp_git_cache")
    ).resolve()
    digest = hashlib.sha256(repo_key.encode("utf-8")).hexdigest()[:16]
    cache_dir = (base / f"project_{project_id}" / f"repo_{digest}.git").resolve()
    if not cache_dir.is_relative_to(base):
        raise AppError(400, "UNSAFE_CACHE_PATH", "非法 Git 缓存目录路径")
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _get_per_run_dir(run_id: int) -> Path:
    base = Path(os.getenv("LOCAL_RUNNER_TEMP_ROOT", str(Path(tempfile.gettempdir()) / "atp_runner_runs"))).resolve()
    base.mkdir(parents=True, exist_ok=True)
    run_dir = (base / f"run_{run_id}_{uuid.uuid4().hex[:8]}").resolve()
    if not run_dir.is_relative_to(base):
        raise AppError(400, "UNSAFE_RUN_DIR", "非法运行目录路径")
    return run_dir


def _build_git_env(auth: GitAuthBundle, temp_files: list[Path]) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", tempfile.gettempdir()),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    if auth.kind in {"https_token", "https_basic"} and auth.secret:
        fd, script_path = tempfile.mkstemp(prefix="atp_askpass_", suffix=".sh")
        p = Path(script_path)
        temp_files.append(p)
        user_val = auth.username or "oauth2"
        # 通过环境变量读取，不把凭据明文写进命令参数
        env["ATP_GIT_USER"] = user_val
        env["ATP_GIT_PASS"] = auth.secret
        script_body = (
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *Username*|*username*) printf '%s\\n' \"$ATP_GIT_USER\" ;;\n"
            "  *) printf '%s\\n' \"$ATP_GIT_PASS\" ;;\n"
            "esac\n"
        )
        os.write(fd, script_body.encode("utf-8"))
        os.close(fd)
        p.chmod(stat.S_IRWXU)
        env["GIT_ASKPASS"] = str(p)
    elif auth.kind == "ssh_key" and auth.secret:
        fd, key_path = tempfile.mkstemp(prefix="atp_ssh_key_")
        kp = Path(key_path)
        temp_files.append(kp)
        os.write(fd, (auth.secret.rstrip() + "\n").encode("utf-8"))
        os.close(fd)
        kp.chmod(stat.S_IRUSR | stat.S_IWUSR)
        ssh_cmd = f"ssh -i {kp} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
        if auth.ssh_known_hosts.strip():
            kfd, kh_path = tempfile.mkstemp(prefix="atp_known_hosts_")
            khp = Path(kh_path)
            temp_files.append(khp)
            os.write(kfd, (auth.ssh_known_hosts.strip() + "\n").encode("utf-8"))
            os.close(kfd)
            khp.chmod(stat.S_IRUSR | stat.S_IWUSR)
            ssh_cmd += f" -o UserKnownHostsFile={khp}"
        env["GIT_SSH_COMMAND"] = ssh_cmd
    return env


def _run_git_cmd(
    args: list[str],
    *,
    cwd: Path | None,
    env: dict[str, str],
    secrets: list[str],
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-c", "http.sslVerify=true", *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raw_err = (proc.stderr or proc.stdout or "未知 Git 错误").strip()
        safe_err = mask_sensitive_text(raw_err, secrets)
        raise RuntimeError(f"Git 命令失败（exit={proc.returncode}）：{safe_err[:500]}")
    return proc


def _resolve_target_sha(cache_dir: Path, branch: str, requested_sha: str, env: dict[str, str], secrets: list[str]) -> str:
    if requested_sha:
        if not _HEX_SHA_RE.match(requested_sha):
            raise RuntimeError(f"非法的指定 Commit SHA：{requested_sha}")
        proc = _run_git_cmd(
            ["--git-dir", str(cache_dir), "rev-parse", "--verify", f"{requested_sha}^{{commit}}"],
            cwd=None,
            env=env,
            secrets=secrets,
            timeout=30,
        )
        return proc.stdout.strip()

    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}", branch):
        proc = subprocess.run(
            ["git", "--git-dir", str(cache_dir), "rev-parse", "--verify", f"{ref}^{{commit}}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    raise RuntimeError(f"远端仓库不存在指定分支或引用：{branch}")


def checkout_remote_repository(
    *,
    project_id: int,
    run_id: int,
    repo_url: str,
    branch: str,
    requested_commit_sha: str = "",
    auth: GitAuthBundle | None = None,
    authorized_hosts: set[str] | None = None,
    allow_local_fixture: bool = False,
) -> CheckoutResult:
    """从远端（Codeup/Git）拉取至受控缓存，解析不可变 SHA 并检出至独立运行目录。"""
    safe_branch = validate_branch_or_sha(branch, label="分支名")
    safe_sha = validate_branch_or_sha(requested_commit_sha, allow_empty=True, label="Commit SHA")
    validate_git_source_url(repo_url, authorized_hosts=authorized_hosts, allow_local_fixture=allow_local_fixture)

    auth_bundle = auth or GitAuthBundle()
    secrets = auth_bundle.secret_values()
    cache_dir = _get_git_cache_dir(project_id, repo_url.strip())
    run_dir = _get_per_run_dir(run_id)
    temp_files: list[Path] = []
    env = _build_git_env(auth_bundle, temp_files)

    try:
        if not (cache_dir / "HEAD").exists():
            if cache_dir.exists():
                shutil.rmtree(cache_dir, ignore_errors=True)
            _run_git_cmd(["clone", "--mirror", repo_url.strip(), str(cache_dir)], cwd=None, env=env, secrets=secrets)
        else:
            _run_git_cmd(["--git-dir", str(cache_dir), "remote", "set-url", "origin", repo_url.strip()], cwd=None, env=env, secrets=secrets, timeout=30)
            _run_git_cmd(["--git-dir", str(cache_dir), "fetch", "--prune", "origin"], cwd=None, env=env, secrets=secrets)

        resolved_sha = _resolve_target_sha(cache_dir, safe_branch, safe_sha, env, secrets)

        # 检出不可变 SHA 到全新 per-run 目录，绝不共享或污染缓存
        _run_git_cmd(["clone", "--no-hardlinks", str(cache_dir), str(run_dir)], cwd=None, env=env, secrets=secrets)
        _run_git_cmd(["checkout", "--detach", resolved_sha], cwd=run_dir, env=env, secrets=secrets, timeout=60)
        return CheckoutResult(
            run_dir=run_dir,
            branch=safe_branch,
            resolved_commit_sha=resolved_sha,
            source_kind="remote_git",
        )
    except Exception:
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)
        raise
    finally:
        for tf in temp_files:
            try:
                tf.unlink(missing_ok=True)
            except OSError:
                pass


def checkout_local_git_workspace(
    *,
    source_root: Path,
    run_id: int,
    branch: str,
    requested_commit_sha: str = "",
) -> CheckoutResult:
    """从授权本地 Git 仓库检出指定分支/SHA 到全新 per-run 目录，不改动开发者原工作区。"""
    safe_branch = validate_branch_or_sha(branch, label="分支名")
    safe_sha = validate_branch_or_sha(requested_commit_sha, allow_empty=True, label="Commit SHA")
    run_dir = _get_per_run_dir(run_id)
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "GIT_TERMINAL_PROMPT": "0"}
    try:
        git_dir = source_root / ".git"
        resolved_sha = _resolve_target_sha(git_dir if git_dir.is_dir() else source_root, safe_branch, safe_sha, env, [])
        _run_git_cmd(["clone", "--no-hardlinks", str(source_root), str(run_dir)], cwd=None, env=env, secrets=[])
        _run_git_cmd(["checkout", "--detach", resolved_sha], cwd=run_dir, env=env, secrets=[], timeout=60)
        return CheckoutResult(
            run_dir=run_dir,
            branch=safe_branch,
            resolved_commit_sha=resolved_sha,
            source_kind="local_git",
        )
    except Exception:
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)
        raise


def resolve_pipeline_run_checkout(
    *,
    project_id: int,
    run_id: int,
    source_root: Path | None,
    repo_url: str,
    branch: str,
    requested_commit_sha: str,
    auth: GitAuthBundle | None,
    authorized_hosts: set[str],
    use_isolated_copy: bool,
) -> CheckoutResult:
    """统一执行流水线代码检出阶段：优先远端 Git，其次本地 Git，最后普通受控目录拷贝。"""
    from app.modules.automation.workspace import prepare_isolated_run_dir

    if repo_url.strip():
        return checkout_remote_repository(
            project_id=project_id,
            run_id=run_id,
            repo_url=repo_url.strip(),
            branch=branch or "main",
            requested_commit_sha=requested_commit_sha,
            auth=auth,
            authorized_hosts=authorized_hosts,
            allow_local_fixture=(settings.ENVIRONMENT != "production"),
        )
    if source_root is None:
        raise RuntimeError("流水线未绑定授权本地项目工作区或远端 Git 仓库")
    if (source_root / ".git").exists():
        return checkout_local_git_workspace(
            source_root=source_root,
            run_id=run_id,
            branch=branch or "main",
            requested_commit_sha=requested_commit_sha,
        )
    if requested_commit_sha:
        raise RuntimeError("非 Git 工作区不支持指定 Commit SHA 检出")
    run_dir = prepare_isolated_run_dir(source_root, run_id=run_id, use_isolated_copy=use_isolated_copy)
    return CheckoutResult(
        run_dir=run_dir,
        branch=branch or "main",
        resolved_commit_sha="",
        source_kind="local_copy",
    )
