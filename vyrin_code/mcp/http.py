"""Streamable HTTP 传输：HTTPX POST JSON-RPC，响应可为 JSON 或 SSE 事件流。"""

from __future__ import annotations

import json
from typing import Any

import httpx
from loguru import logger

from .. import __version__
from ..config import McpServerConfig
from ..exceptions import ToolError
from .connection import (
    CLIENT_NAME,
    PROTOCOL_VERSION,
    McpConnection,
    McpPromptDescription,
    McpResourceDescription,
    McpToolDescription,
)
from .rpc import (
    build_notification,
    build_request,
    extract_prompt_messages,
    extract_resource_contents,
    extract_text,
    parse_response,
)

# HTTP 单次请求超时（秒）
_HTTP_TIMEOUT = 60.0


class HttpMcpConnection(McpConnection):
    """通过 Streamable HTTP 端点与远程 MCP server 通信。"""

    def __init__(self, server: McpServerConfig) -> None:
        self.server = server
        self._client: httpx.AsyncClient | None = None
        self._id = 0
        self._session_id: str | None = None

    def _next_id(self) -> int:
        """自增请求序号。"""
        self._id += 1
        return self._id

    async def initialize(self) -> None:
        """创建 HTTP 客户端并完成 initialize 握手。"""
        self._client = httpx.AsyncClient(timeout=_HTTP_TIMEOUT)
        init_result = await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": __version__},
            },
        )
        await self._notify("notifications/initialized")
        version = (init_result or {}).get("protocolVersion", "?")
        logger.debug("MCP HTTP {} 握手完成，协议版本 {}", self.server.name, version)

    async def list_tools(self) -> list[McpToolDescription]:
        """调用 tools/list 发现远程工具。"""
        result = await self._request("tools/list", {})
        tools = (result or {}).get("tools") or []
        descriptions: list[McpToolDescription] = []
        for tool in tools:
            descriptions.append(
                McpToolDescription(
                    name=str(tool.get("name", "")),
                    description=str(tool.get("description") or ""),
                    input_schema=tool.get("inputSchema") or {"type": "object", "properties": {}},
                )
            )
        return descriptions

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        """调用 tools/call 并抽取文本结果。"""
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        return extract_text(result or {})

    async def list_resources(self) -> list[McpResourceDescription]:
        """调用 resources/list 发现远程资源。"""
        result = await self._request("resources/list", {})
        items = (result or {}).get("resources") or []
        return [
            McpResourceDescription(
                uri=str(item.get("uri", "")),
                name=str(item.get("name") or item.get("uri", "")),
                description=str(item.get("description") or ""),
                mime_type=str(item.get("mimeType") or ""),
            )
            for item in items
        ]

    async def read_resource(self, uri: str) -> str:
        """调用 resources/read 读取指定资源内容。"""
        result = await self._request("resources/read", {"uri": uri})
        return extract_resource_contents(result or {})

    async def list_prompts(self) -> list[McpPromptDescription]:
        """调用 prompts/list 发现提示模板。"""
        result = await self._request("prompts/list", {})
        items = (result or {}).get("prompts") or []
        return [
            McpPromptDescription(
                name=str(item.get("name", "")),
                description=str(item.get("description") or ""),
                arguments=list(item.get("arguments") or []),
            )
            for item in items
        ]

    async def get_prompt(self, name: str, arguments: dict[str, Any]) -> str:
        """调用 prompts/get 取提示模板渲染后的消息文本。"""
        result = await self._request("prompts/get", {"name": name, "arguments": arguments})
        return extract_prompt_messages(result or {})

    async def close(self) -> None:
        """关闭 HTTP 客户端连接。"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _headers(self) -> dict[str, str]:
        """组装请求头：协议版本、会话标识与配置附加头。"""
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        headers.update(self.server.headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any] | list[dict[str, Any]]:
        """发送一条 JSON-RPC 消息，按 Content-Type 解析 JSON 或 SSE。"""
        if self._client is None:
            raise ToolError("HTTP MCP 客户端未初始化")
        response = await self._client.post(
            self.server.url,
            headers=self._headers(),
            content=json.dumps(payload, ensure_ascii=False),
        )
        session_id = response.headers.get("Mcp-Session-Id")
        if session_id:
            self._session_id = session_id
        if response.status_code >= 400:
            raise ToolError(f"MCP HTTP {response.status_code}: {response.text[:200]}")

        content_type = response.headers.get("Content-Type", "")
        if "text/event-stream" in content_type:
            return self._parse_sse(response.text)
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise ToolError(f"MCP HTTP 响应非 JSON：{exc}") from exc

    @staticmethod
    def _parse_sse(text: str) -> dict[str, Any]:
        """解析 SSE `data:` 行，返回最后一条 JSON-RPC 消息。"""
        messages: list[dict[str, Any]] = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data:
                continue
            try:
                messages.append(json.loads(data))
            except json.JSONDecodeError:
                continue
        if not messages:
            raise ToolError("MCP SSE 未返回消息")
        return messages[-1]

    async def _request(self, method: str, params: dict[str, Any] | None) -> Any:
        """发送请求并匹配同 id 响应；SSE 多消息时取匹配项。"""
        request_id = self._next_id()
        payload = build_request(request_id, method, params)
        response_payload = await self._post(payload)
        if isinstance(response_payload, list):
            matched = next((item for item in response_payload if item.get("id") == request_id), None)
            response_payload = matched or response_payload[-1]
        return parse_response(response_payload)

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """发送无需响应的通知。"""
        await self._post(build_notification(method, params))
