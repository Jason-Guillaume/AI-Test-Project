"""安全无状态编解码、JSON 格式化、字符串转换与摘要工具（纯标准库实现，禁止 eval/exec 与任意文件访问）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from typing import Any
from urllib.parse import quote, unquote


def base64_encode(text: str) -> dict[str, Any]:
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return {"result": encoded}


def base64_decode(text: str) -> dict[str, Any]:
    decoded = base64.b64decode(text.encode("ascii")).decode("utf-8")
    return {"result": decoded}


def url_encode(text: str) -> dict[str, Any]:
    return {"result": quote(text, safe="")}


def url_decode(text: str) -> dict[str, Any]:
    return {"result": unquote(text)}


def json_format(text: str, indent: int = 2) -> dict[str, Any]:
    obj = json.loads(text)
    return {"result": json.dumps(obj, ensure_ascii=False, indent=indent)}


def string_case(text: str) -> dict[str, Any]:
    words = [w for w in re.split(r"[\s_\-]+", text.strip()) if w]
    snake = "_".join(w.lower() for w in words)
    camel = words[0].lower() + "".join(w.capitalize() for w in words[1:]) if words else ""
    pascal = "".join(w.capitalize() for w in words)
    return {
        "upper": text.upper(),
        "lower": text.lower(),
        "snake_case": snake,
        "camel_case": camel,
        "pascal_case": pascal,
    }


def hash_text(text: str, algorithm: str = "sha256") -> dict[str, Any]:
    alg = algorithm.lower()
    if alg not in {"sha256", "sha512", "sha1", "md5"}:
        raise ValueError(f"不支持的摘要算法：{algorithm}")
    digest = hashlib.new(alg, text.encode("utf-8")).hexdigest()
    return {"algorithm": alg, "result": digest}


def hmac_sha256(text: str, secret: str) -> dict[str, Any]:
    digest = hmac.new(secret.encode("utf-8"), text.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"algorithm": "hmac-sha256", "result": digest}
