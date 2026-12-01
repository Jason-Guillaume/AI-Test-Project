"""防 SSRF / DNS Rebinding 的受控出站 HTTP 传输层。

源码复用自 jamofer/testjam (commit c23f6767, MIT) backend/testjam/services/outbound_http.py。
核心机制：
1. 一次性解析目标主机 DNS 并校验全部解析结果，拒绝私网、回环、链路本地、云元数据等非公网地址；
2. 将连接目标 Pin 到已校验 IP，同时保留原始 Host 与 TLS SNI 主机名；
3. 禁止自动跟随重定向，忽略环境代理，防止通过代理或 302 跳转绕过 SSRF 检查。
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket

import httpx

from app.core.config import settings

SNI_EXTENSION = "sni_hostname"
NEXT_ADDRESS_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)


class BlockedDestinationError(Exception):
    """目标地址命中 SSRF 拦截规则时抛出。"""


def build_guarded_client(timeout: float = 15.0) -> httpx.Client:
    """构造带 SSRF 防护的同步 httpx 客户端。"""
    return httpx.Client(
        timeout=timeout,
        transport=GuardedTransport(),
        follow_redirects=False,
        trust_env=False,
    )


def build_guarded_async_client(timeout: float = 15.0) -> httpx.AsyncClient:
    """构造带 SSRF 防护的异步 httpx 客户端。"""
    return httpx.AsyncClient(
        timeout=timeout,
        transport=AsyncGuardedTransport(),
        follow_redirects=False,
        trust_env=False,
    )


class GuardedTransport(httpx.BaseTransport):
    """同步 DNS Pinning SSRF 防护传输层。"""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        *fallible, last = _pinned_requests(request)
        for candidate in fallible:
            try:
                return self._transport.handle_request(candidate)
            except NEXT_ADDRESS_ERRORS:
                continue
        return self._transport.handle_request(last)

    def close(self) -> None:
        self._transport.close()


class AsyncGuardedTransport(httpx.AsyncBaseTransport):
    """异步 DNS Pinning SSRF 防护传输层。"""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        *fallible, last = await asyncio.to_thread(_pinned_requests, request)
        for candidate in fallible:
            try:
                return await self._transport.handle_async_request(candidate)
            except NEXT_ADDRESS_ERRORS:
                continue
        return await self._transport.handle_async_request(last)

    async def aclose(self) -> None:
        await self._transport.aclose()


def _pinned_requests(request: httpx.Request) -> list[httpx.Request]:
    host = _parse_host(request.url)
    if _is_allowed_host(host):
        return [request]
    addresses = _resolve(host)
    if not addresses:
        raise httpx.ConnectError(f"无法解析目标主机: {host}", request=request)
    if any(_is_blocked(address) for address in addresses):
        raise BlockedDestinationError(
            f"目标主机 {host} 解析到非公网或受限地址，已被 SSRF 防护拦截"
        )
    if _is_ip_literal(host):
        return [request]
    return [_pin(request, host, address) for address in addresses]


def _pin(request: httpx.Request, host: str, address: str) -> httpx.Request:
    return httpx.Request(
        request.method,
        request.url.copy_with(host=address),
        headers=request.headers,
        stream=request.stream,
        extensions={**request.extensions, SNI_EXTENSION: host},
    )


def _parse_host(url: httpx.URL) -> str:
    host = url.raw_host.decode("ascii")
    if not host:
        raise BlockedDestinationError(f"URL 缺少有效主机名: {url}")
    return host


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_allowed_host(host: str) -> bool:
    allowed = settings.outbound_allowed_host_list
    lower_host = host.lower()
    for entry in allowed:
        if entry == lower_host:
            return True
        if entry.startswith("*.") and lower_host.endswith(entry[1:]):
            return True
    return False


def _resolve(host: str) -> list[str]:
    if _is_ip_literal(host):
        return [host]
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    seen: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in seen:
            seen.append(addr)
    return seen


def _is_blocked(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return not ip.is_global
