"""接口测试、契约测试与数据工厂测试公共受控 HTTP 靶机与项目夹具。"""
from __future__ import annotations

import http.server
import json
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import ensure_admin_headers, register_and_login


class ApiTargetHandler(http.server.BaseHTTPRequestHandler):
    """本地受控 HTTP 靶机：支持正常/异常、鉴权、文件上传、幂等重试计数、造数与清理。"""

    get_flaky_attempts = 0
    post_flaky_attempts = 0
    provisioned_items: dict[str, dict[str, Any]] = {}
    deleted_ids: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/v1/orders/"):
            oid = self.path.split("/v1/orders/")[1].split("?")[0]
            auth = self.headers.get("Authorization", "")
            api_key = self.headers.get("X-API-Key", "")
            if auth != "Bearer secret-tok-888" and api_key != "k-secret-999":
                self._json(401, {"code": "UNAUTHORIZED"})
                return
            self._json(200, {"order_id": oid, "status": "paid", "amount": 99.5}, extra_headers={"X-Order-Trace": f"tr-{oid}"})
        elif self.path == "/v1/flaky-get":
            type(self).get_flaky_attempts += 1
            if type(self).get_flaky_attempts == 1:
                self._json(503, {"error": "temporary unavailable"})
            else:
                self._json(200, {"ok": True, "attempts": type(self).get_flaky_attempts})
        elif self.path.startswith("/contract/items"):
            if "limit=0" in self.path or "limit=-" in self.path or "limit=abc" in self.path:
                self._json(422, {"detail": "invalid limit"})
                return
            self._json(200, {"items": [{"id": 1, "name": "book"}], "total": 1})
        elif self.path.startswith("/contract/broken"):
            # 故意违反契约：返回字符串而非 integer
            self._json(200, {"count": "not-an-integer"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b""
        if self.path == "/v1/upload":
            ct = self.headers.get("Content-Type", "")
            has_boundary = "multipart/form-data" in ct
            has_content = b"hello-upload-file" in raw and b"report.txt" in raw
            self._json(200 if (has_boundary and has_content) else 400, {"uploaded": has_boundary and has_content, "size": len(raw)})
        elif self.path == "/v1/form":
            text = raw.decode("utf-8", errors="ignore")
            self._json(200, {"form_raw": text, "ok": "username=alice" in text})
        elif self.path == "/v1/flaky-post":
            type(self).post_flaky_attempts += 1
            self._json(503, {"error": "post failed", "attempts": type(self).post_flaky_attempts})
        elif self.path == "/v1/test-users":
            data = json.loads(raw.decode("utf-8"))
            uid = f"u-{len(type(self).provisioned_items) + 1}"
            type(self).provisioned_items[uid] = data
            self._json(201, {"id": uid, "name": data.get("name", "")})
        else:
            self._json(200, {"echo": raw.decode("utf-8", errors="ignore")})

    def do_DELETE(self) -> None:  # noqa: N802
        if self.path.startswith("/v1/test-users/"):
            uid = self.path.split("/v1/test-users/")[1]
            type(self).provisioned_items.pop(uid, None)
            type(self).deleted_ids.append(uid)
            self._json(200, {"deleted": uid})
        else:
            self._json(404, {"error": "not found"})

    def _json(self, status: int, body: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode("utf-8"))

    def log_message(self, *args: Any) -> None:
        pass


def setup_api_project(
    client: TestClient, username: str, slug: str, key: str, target_port: int | None = None
) -> tuple[dict[str, str], int, int, int]:
    uid, tok = register_and_login(client, username, f"{username}@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    h_admin = ensure_admin_headers(client)
    org_id = client.post("/api/v1/organizations", headers=h_admin, json={"name": f"Org-{slug}", "slug": slug}).json()["id"]
    pid = client.post("/api/v1/projects", headers=h_admin, json={"organization_id": org_id, "name": f"Proj-{key}", "key": key}).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    base_url = f"http://127.0.0.1:{target_port}" if target_port else "http://127.0.0.1:9999"
    env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h_admin,
        json={"name": "staging", "base_url": base_url, "variables": {"env_tag": "stg"}, "is_default": True, "is_production": False},
    ).json()["id"]
    prod_env_id = client.post(
        f"/api/v1/projects/{pid}/environments",
        headers=h_admin,
        json={"name": "prod", "base_url": base_url, "is_default": False, "is_production": True},
    ).json()["id"]
    if target_port is not None:
        client.post(
            f"/api/v1/projects/{pid}/targets",
            headers=h_admin,
            json={"scheme": "http", "host": "127.0.0.1", "port": target_port, "allow_active_scan": False, "note": "本地靶机"},
        )
    return h, pid, env_id, prod_env_id
