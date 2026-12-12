"""stdio 传输：子进程 stdin/stdout 按行收发 JSON-RPC，stderr 单独排空。"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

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


class StdioMcpConnection(McpConnection):
    """通过本地子进程标准输入输出与 MCP server 通信。"""

    def __init__(self, server: McpServerConfig) -> None:
        self.server = server
        self._proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._lock = asyncio.Lock()
        self._stderr_task: asyncio.Task[None] | None = None

    def _next_id(self) -> int:
        """自增请求序号，保证响应可关联。"""
        self._id += 1
        return self._id

    async def initialize(self) -> None:
        """启动子进程并完成 initialize 握手。"""
        env = os.environ.copy()
        env.update(self.server.env)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self.server.command,
                *self.server.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            raise ToolError(f"无法启动 MCP 子进程 {self.server.command}：{exc}") from exc

        self._stderr_task = asyncio.create_task(self._drain_stderr())
        init_result = await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": __version__},
            },
        )
        await self._send_notification("notifications/initialized")
        version = (init_result or {}).get("protocolVersion", "?")
        logger.debug("MCP server {} 握手完成，协议版本 {}", self.server.name, version)

    async def list_tools(self) -> list[McpToolDescription]:
        """调用 tools/list，把返回的工具描述转成内部结构。"""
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
        """终止子进程并回收后台读取任务。"""
        if self._proc is not None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=2)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    self._proc.kill()
                except ProcessLookupError:
                    pass
            self._proc = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None

    async def _drain_stderr(self) -> None:
        """后台排空 stderr，避免子进程因管道写满而阻塞。"""
        while self._proc is not None and self._proc.stderr is not None:
            line = await self._proc.stderr.readline()
            if not line:
                break
            logger.debug("MCP {} stderr: {}", self.server.name, line.decode("utf-8", "replace").strip())

    async def _write_line(self, message: dict[str, Any]) -> None:
        """把一条 JSON-RPC 消息写入子进程 stdin。"""
        if self._proc is None or self._proc.stdin is None:
            raise ToolError("MCP 子进程未启动")
        payload = json.dumps(message, ensure_ascii=False)
        self._proc.stdin.write(payload.encode("utf-8"))
        await self._proc.stdin.drain()

    async def _send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        """发送无需响应的通知。"""
        await self._write_line(build_notification(method, params))

    async def _request(self, method: str, params: dict[str, Any] | None) -> Any:
        """串行发送请求并等待同 id 响应；跳过通知与杂项非 JSON 行。"""
        if self._proc is None or self._proc.stdout is None:
            raise ToolError("MCP 子进程未启动")
        async with self._lock:
            request_id = self._next_id()
            await self._write_line(build_request(request_id, method, params))
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    raise ToolError("MCP 子进程 stdout 已关闭")
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if payload.get("id") != request_id:
                    continue
                return parse_response(payload)
