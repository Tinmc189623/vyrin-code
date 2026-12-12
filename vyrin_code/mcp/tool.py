"""把 MCP 工具描述适配成内置工具，桥接到对应连接转发调用。"""

from __future__ import annotations

from typing import Any

from ..exceptions import ToolError
from ..tools.base import BaseTool, ToolContext
from .connection import McpConnection, McpToolDescription


class McpTool(BaseTool):
    """桥接单个 MCP server 工具；对外名带 server 前缀，避免跨服重名冲突。"""

    def __init__(self, server_name: str, desc: McpToolDescription, connection: McpConnection) -> None:
        self._server_name = server_name
        self._mcp_name = desc.name
        self._connection = connection
        self.name = f"{server_name}__{desc.name}"
        self.description = desc.description
        self.parameters = desc.input_schema or {"type": "object", "properties": {}}

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        """转发到 MCP server 的 tools/call；异常统一转成 ToolError 回灌。"""
        try:
            return await self._connection.call_tool(self._mcp_name, args)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"MCP 工具调用失败：{type(exc).__name__}: {exc}") from exc


class McpResourceTool(BaseTool):
    """桥接 MCP 资源读取：统一入口传 URI，转发到 resources/read。"""

    def __init__(self, server_name: str, connection: McpConnection) -> None:
        self._server_name = server_name
        self._connection = connection
        self.name = f"{server_name}__read_resource"
        self.description = "读取该 MCP server 暴露的资源内容，参数为资源 URI。"
        self.parameters: dict[str, Any] = {
            "type": "object",
            "properties": {
                "uri": {"type": "string", "description": "资源 URI，取自该 server 的资源清单"},
            },
            "required": ["uri"],
        }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        """按 URI 读取资源；缺 URI 或转发失败转成 ToolError。"""
        uri = str(args.get("uri") or "").strip()
        if not uri:
            raise ToolError("读取资源缺少 uri 参数")
        try:
            return await self._connection.read_resource(uri)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"MCP 资源读取失败：{type(exc).__name__}: {exc}") from exc


class McpPromptTool(BaseTool):
    """桥接 MCP 提示模板：统一入口传名称与参数，转发到 prompts/get。"""

    def __init__(self, server_name: str, connection: McpConnection) -> None:
        self._server_name = server_name
        self._connection = connection
        self.name = f"{server_name}__get_prompt"
        self.description = "调用该 MCP server 的提示模板，参数为模板名称与键值参数。"
        self.parameters: dict[str, Any] = {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "提示模板名称，取自该 server 的提示清单"},
                "arguments": {"type": "object", "description": "模板键值参数", "default": {}},
            },
            "required": ["name"],
        }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        """按名称取提示模板；缺名称或转发失败转成 ToolError。"""
        name = str(args.get("name") or "").strip()
        if not name:
            raise ToolError("获取提示模板缺少 name 参数")
        arguments = args.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ToolError("提示模板 arguments 必须是对象")
        try:
            return await self._connection.get_prompt(name, arguments)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"MCP 提示模板调用失败：{type(exc).__name__}: {exc}") from exc
