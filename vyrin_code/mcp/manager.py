"""MCP 连接管理：启动时发现 server 的工具、资源与提示并注册，退出时统一关闭连接。"""

from __future__ import annotations

from loguru import logger

from ..config import AppConfig, McpServerConfig
from ..tools.base import ToolRegistry
from .connection import McpConnection, McpPromptDescription, McpResourceDescription
from .http import HttpMcpConnection
from .stdio import StdioMcpConnection
from .tool import McpPromptTool, McpResourceTool, McpTool


class McpManager:
    """持有全部 MCP 连接，负责按配置接入、发现工具/资源/提示与释放资源。"""

    def __init__(self, config: AppConfig, registry: ToolRegistry) -> None:
        self.config = config
        self.registry = registry
        self._connections: list[McpConnection] = []
        self._resources: list[tuple[str, McpResourceDescription]] = []
        self._prompts: list[tuple[str, McpPromptDescription]] = []

    @staticmethod
    def _build(server: McpServerConfig) -> McpConnection:
        """按传输方式构造对应连接。"""
        if server.transport == "http":
            return HttpMcpConnection(server)
        return StdioMcpConnection(server)

    async def discover_and_register(self) -> int:
        """遍历启用的 server，握手并注册工具/资源/提示桥接；返回成功接入的 server 数量。"""
        if not self.config.mcp.enabled:
            return 0
        connected = 0
        for server in self.config.mcp.servers:
            if not server.enabled:
                continue
            connection = self._build(server)
            try:
                await connection.initialize()
                tool_descs = await connection.list_tools()
                for desc in tool_descs:
                    self.registry.register(McpTool(server.name, desc, connection))
                resource_count = await self._discover_resources(server.name, connection)
                prompt_count = await self._discover_prompts(server.name, connection)
                self._connections.append(connection)
                connected += 1
                logger.info(
                    "MCP server {} 接入 {} 工具 / {} 资源 / {} 提示",
                    server.name,
                    len(tool_descs),
                    resource_count,
                    prompt_count,
                )
            except Exception as exc:
                logger.warning("MCP server {} 接入失败：{}", server.name, exc)
                await connection.close()
        return connected

    async def _discover_resources(self, server_name: str, connection: McpConnection) -> int:
        """发现资源并注册统一读取桥接；server 不支持 resources 时容错跳过。返回收录条数。"""
        try:
            descriptions = await connection.list_resources()
        except Exception as exc:
            logger.debug("server {} 未提供 resources：{}", server_name, exc)
            return 0
        if not descriptions:
            return 0
        self.registry.register(McpResourceTool(server_name, connection))
        self._resources.extend((server_name, desc) for desc in descriptions)
        return len(descriptions)

    async def _discover_prompts(self, server_name: str, connection: McpConnection) -> int:
        """发现提示模板并注册统一获取桥接；server 不支持 prompts 时容错跳过。返回收录条数。"""
        try:
            descriptions = await connection.list_prompts()
        except Exception as exc:
            logger.debug("server {} 未提供 prompts：{}", server_name, exc)
            return 0
        if not descriptions:
            return 0
        self.registry.register(McpPromptTool(server_name, connection))
        self._prompts.extend((server_name, desc) for desc in descriptions)
        return len(descriptions)

    async def close(self) -> None:
        """关闭全部已接入连接，逐个容错不互相影响。"""
        for connection in self._connections:
            try:
                await connection.close()
            except Exception as exc:
                logger.warning("关闭 MCP 连接失败：{}", exc)
        self._connections.clear()

    def mcp_summary(self) -> str:
        """拼出 MCP 资源与提示清单文本，供注入系统提示。"""
        blocks: list[str] = []
        if self._resources:
            lines = ["## MCP 资源", "可通过 `<server>__read_resource` 传 URI 读取："]
            for server, resource in self._resources:
                lines.append(f"- [{server}] {resource.uri} — {resource.description or resource.name}")
            blocks.append("\n".join(lines))
        if self._prompts:
            lines = ["## MCP 提示模板", "可通过 `<server>__get_prompt` 传名称与参数获取："]
            for server, prompt in self._prompts:
                args = ", ".join(
                    str(item.get("name", "")) for item in prompt.arguments if isinstance(item, dict)
                )
                suffix = f"（参数：{args}）" if args else ""
                lines.append(f"- [{server}] {prompt.name} — {prompt.description or ''}{suffix}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)
